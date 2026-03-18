"""
broker.py
---------
Alpaca Markets order execution wrapper.

Responsibilities:
  - Submit market orders and bracket orders (entry + stop-loss + take-profit)
  - Check existing positions and open orders before submitting (dedup)
  - Log every order attempt and result to a timestamped file
  - Retry failed API calls with exponential backoff (max 3 attempts)

All methods are safe to call in paper-trading mode (default).
Real-money trading requires ALPACA_BASE_URL to be set to the live endpoint.
"""

import logging
import time
from functools import wraps
from typing import Optional

import config

logger = logging.getLogger(__name__)

# Dedicated order log (separate from the main application log)
order_logger = logging.getLogger("order_log")


def _setup_order_logger(filepath: str = "orders.log") -> None:
    """
    Configure a dedicated file handler for the order logger if not already set.

    Args:
        filepath (str): Path to the order log file.

    Side effects:
        Adds a FileHandler to the "order_log" logger.
    """
    if not order_logger.handlers:
        handler = logging.FileHandler(filepath)
        handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)s | %(message)s")
        )
        order_logger.addHandler(handler)
        order_logger.setLevel(logging.INFO)
        order_logger.propagate = False


_setup_order_logger()


# ---------------------------------------------------------------------------
# Retry decorator
# ---------------------------------------------------------------------------

def _with_retry(max_attempts: int = 3, base_delay: float = 1.0):
    """
    Decorator factory that retries a function on exception with exponential backoff.

    Args:
        max_attempts (int): Maximum number of attempts (default 3).
        base_delay (float): Initial delay in seconds; doubles each retry.

    Returns:
        Callable: Decorator that wraps a function with retry logic.
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            last_exc = None
            for attempt in range(1, max_attempts + 1):
                try:
                    return func(*args, **kwargs)
                except Exception as exc:
                    last_exc = exc
                    wait = base_delay * (2 ** (attempt - 1))
                    logger.error(
                        "[Retry %d/%d] %s failed: %s. Retrying in %.1fs...",
                        attempt, max_attempts, func.__name__, exc, wait,
                    )
                    if attempt < max_attempts:
                        time.sleep(wait)
            logger.error("%s failed after %d attempts.", func.__name__, max_attempts)
            raise last_exc
        return wrapper
    return decorator


# ---------------------------------------------------------------------------
# Alpaca client factory
# ---------------------------------------------------------------------------

def _get_trading_client():
    """
    Create and return an authenticated Alpaca TradingClient.

    Returns:
        alpaca.trading.client.TradingClient: Authenticated client instance.

    Raises:
        ImportError: If alpaca-py is not installed.
        Exception: If authentication fails.
    """
    try:
        from alpaca.trading.client import TradingClient
    except ImportError as exc:
        raise ImportError("alpaca-py is not installed. Run: pip install alpaca-py") from exc

    paper = "paper-api" in config.ALPACA_BASE_URL
    return TradingClient(
        api_key=config.ALPACA_API_KEY,
        secret_key=config.ALPACA_SECRET_KEY,
        paper=paper,
    )


# ---------------------------------------------------------------------------
# Position / order inspection
# ---------------------------------------------------------------------------

@_with_retry(max_attempts=3)
def get_open_positions() -> dict[str, dict]:
    """
    Fetch all currently open positions from Alpaca.

    Returns:
        dict[str, dict]: Mapping of ticker → position details dict with keys:
                         "qty" (int), "avg_entry_price" (float), "market_value" (float).

    Side effects:
        Makes an authenticated API request.
    """
    client = _get_trading_client()
    positions = client.get_all_positions()
    result = {}
    for pos in positions:
        result[pos.symbol] = {
            "qty": int(pos.qty),
            "avg_entry_price": float(pos.avg_entry_price),
            "market_value": float(pos.market_value),
        }
    logger.info("Open positions: %s", list(result.keys()))
    return result


@_with_retry(max_attempts=3)
def get_open_orders() -> dict[str, list]:
    """
    Fetch all open (pending) orders from Alpaca, grouped by symbol.

    Returns:
        dict[str, list]: Mapping of ticker → list of order-id strings.

    Side effects:
        Makes an authenticated API request.
    """
    from alpaca.trading.requests import GetOrdersRequest
    from alpaca.trading.enums import QueryOrderStatus

    client = _get_trading_client()
    request = GetOrdersRequest(status=QueryOrderStatus.OPEN)
    orders = client.get_orders(filter=request)
    result: dict[str, list] = {}
    for order in orders:
        result.setdefault(order.symbol, []).append(str(order.id))
    logger.info("Open orders for symbols: %s", list(result.keys()))
    return result


@_with_retry(max_attempts=3)
def get_account_info() -> dict:
    """
    Fetch account equity and cash from Alpaca.

    Returns:
        dict: Keys "equity" (float), "cash" (float), "buying_power" (float).

    Side effects:
        Makes an authenticated API request.
    """
    client = _get_trading_client()
    account = client.get_account()
    info = {
        "equity": float(account.equity),
        "cash": float(account.cash),
        "buying_power": float(account.buying_power),
    }
    logger.info("Account — equity: $%.2f  cash: $%.2f  buying_power: $%.2f", **info)
    return info


# ---------------------------------------------------------------------------
# Order submission
# ---------------------------------------------------------------------------

@_with_retry(max_attempts=3)
def submit_bracket_order(
    ticker: str,
    shares: int,
    stop_loss_price: float,
    take_profit_price: float,
) -> Optional[str]:
    """
    Submit a bracket order: market buy + stop-loss leg + take-profit leg.

    Checks for existing positions and open orders first to prevent duplicates.

    Args:
        ticker (str): Stock symbol.
        shares (int): Number of shares to buy.
        stop_loss_price (float): Hard stop-loss limit price.
        take_profit_price (float): Take-profit limit price.

    Returns:
        str | None: Alpaca order ID if submitted, None if skipped.

    Side effects:
        Submits an order to Alpaca; writes to the order log.
    """
    from alpaca.trading.requests import MarketOrderRequest, TakeProfitRequest, StopLossRequest
    from alpaca.trading.enums import OrderSide, TimeInForce, OrderClass

    # --- Duplicate check ---
    open_positions = get_open_positions()
    open_orders    = get_open_orders()

    if ticker in open_positions:
        logger.info("[%s] Already have an open position — skipping BUY.", ticker)
        order_logger.info("[%s] SKIPPED BUY — existing position", ticker)
        return None

    if ticker in open_orders:
        logger.info("[%s] Already have an open order — skipping BUY.", ticker)
        order_logger.info("[%s] SKIPPED BUY — open order exists", ticker)
        return None

    # --- Build request ---
    request = MarketOrderRequest(
        symbol=ticker,
        qty=shares,
        side=OrderSide.BUY,
        time_in_force=TimeInForce.DAY,
        order_class=OrderClass.BRACKET,
        take_profit=TakeProfitRequest(limit_price=take_profit_price),
        stop_loss=StopLossRequest(stop_price=stop_loss_price),
    )

    order_logger.info(
        "[%s] SUBMITTING BRACKET BUY | qty=%d stop=%.2f target=%.2f",
        ticker, shares, stop_loss_price, take_profit_price,
    )
    logger.info(
        "[%s] Submitting bracket order: %d shares | stop=%.2f | target=%.2f",
        ticker, shares, stop_loss_price, take_profit_price,
    )

    client = _get_trading_client()
    order = client.submit_order(request)
    order_id = str(order.id)

    order_logger.info("[%s] ORDER SUBMITTED | id=%s", ticker, order_id)
    logger.info("[%s] Order submitted. ID: %s", ticker, order_id)
    return order_id


@_with_retry(max_attempts=3)
def submit_market_sell(ticker: str, shares: Optional[int] = None) -> Optional[str]:
    """
    Submit a market sell order for an existing position.

    If `shares` is None, liquidates the full position.

    Args:
        ticker (str): Stock symbol.
        shares (int | None): Number of shares to sell; None = close all.

    Returns:
        str | None: Alpaca order ID if submitted, None if no position exists.

    Side effects:
        Submits an order to Alpaca; writes to the order log.
    """
    from alpaca.trading.requests import MarketOrderRequest
    from alpaca.trading.enums import OrderSide, TimeInForce

    open_positions = get_open_positions()
    if ticker not in open_positions:
        logger.info("[%s] No open position to sell.", ticker)
        order_logger.info("[%s] SKIPPED SELL — no open position", ticker)
        return None

    qty = shares if shares is not None else open_positions[ticker]["qty"]
    request = MarketOrderRequest(
        symbol=ticker,
        qty=qty,
        side=OrderSide.SELL,
        time_in_force=TimeInForce.DAY,
    )

    order_logger.info("[%s] SUBMITTING MARKET SELL | qty=%d", ticker, qty)
    logger.info("[%s] Submitting market sell: %d shares", ticker, qty)

    client = _get_trading_client()
    order = client.submit_order(request)
    order_id = str(order.id)

    order_logger.info("[%s] SELL ORDER SUBMITTED | id=%s", ticker, order_id)
    logger.info("[%s] Sell order submitted. ID: %s", ticker, order_id)
    return order_id


@_with_retry(max_attempts=3)
def cancel_all_orders() -> int:
    """
    Cancel all open orders (used at end-of-day or on daily loss limit breach).

    Returns:
        int: Number of orders cancelled.

    Side effects:
        Cancels orders via Alpaca API; logs the count.
    """
    client = _get_trading_client()
    cancel_statuses = client.cancel_orders()
    count = len(cancel_statuses)
    logger.info("Cancelled %d open orders.", count)
    order_logger.info("CANCEL ALL ORDERS | count=%d", count)
    return count


@_with_retry(max_attempts=3)
def close_all_positions() -> None:
    """
    Close all open positions via Alpaca's close-all endpoint.

    Use with caution. Intended for end-of-day flattening or emergency exits.

    Side effects:
        Submits close orders for all open positions; logs each closure.
    """
    client = _get_trading_client()
    client.close_all_positions(cancel_orders=True)
    logger.info("All positions closed.")
    order_logger.info("CLOSE ALL POSITIONS")
