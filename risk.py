"""
risk.py
-------
Risk management layer for the momentum trading bot.

All execution decisions must pass through this module BEFORE any order
is submitted to the broker. Implements:
  1. Position sizing   — risk-adjusted share count per trade
  2. Stop-loss price   — hard stop below entry
  3. Take-profit price — optional trailing target above entry
  4. Daily loss limit  — halt all trading if portfolio is down too much
  5. Max open positions — cap concurrent holdings

Parameters come from config.py. This module has NO side effects beyond
logging; it never submits orders.
"""

import logging
from dataclasses import dataclass

import config

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TradeParams:
    """
    Calculated trade parameters for a proposed entry.

    Attributes:
        ticker (str): Stock symbol.
        shares (int): Number of shares to buy (0 = do not trade).
        entry_price (float): Proposed entry price.
        stop_loss_price (float): Hard stop-loss price.
        take_profit_price (float): Target take-profit price.
        dollar_risk (float): Maximum dollar loss if stop is hit.
        approved (bool): Whether risk checks passed.
        rejection_reason (str): Human-readable reason if not approved.
    """
    ticker: str
    shares: int
    entry_price: float
    stop_loss_price: float
    take_profit_price: float
    dollar_risk: float
    approved: bool
    rejection_reason: str = ""


# ---------------------------------------------------------------------------
# 1. Position sizing
# ---------------------------------------------------------------------------

def calculate_position_size(
    portfolio_value: float,
    entry_price: float,
    stop_loss_price: float,
    max_risk_per_trade: float = None,
) -> int:
    """
    Calculate the number of shares to buy based on a fixed-risk model.

    Formula:
        dollar_risk   = portfolio_value * max_risk_per_trade
        share_risk    = entry_price - stop_loss_price
        shares        = floor(dollar_risk / share_risk)

    Args:
        portfolio_value (float): Total account equity in dollars.
        entry_price (float): Proposed entry price per share.
        stop_loss_price (float): Hard stop-loss price per share.
        max_risk_per_trade (float): Fraction of portfolio to risk per trade.
                                    Defaults to config.MAX_RISK_PER_TRADE.

    Returns:
        int: Number of whole shares to buy. Returns 0 if the calculation
             is invalid (e.g. stop >= entry).

    Side effects:
        Logs the sizing calculation at INFO level.
    """
    max_risk = max_risk_per_trade if max_risk_per_trade is not None else config.MAX_RISK_PER_TRADE

    share_risk = entry_price - stop_loss_price
    if share_risk <= 0:
        logger.warning(
            "Stop-loss price (%.2f) >= entry price (%.2f); position size = 0",
            stop_loss_price, entry_price,
        )
        return 0

    dollar_risk = portfolio_value * max_risk
    shares = int(dollar_risk / share_risk)

    logger.info(
        "Position size: portfolio=%.2f risk=%.2f%% dollar_risk=%.2f "
        "share_risk=%.4f → %d shares",
        portfolio_value, max_risk * 100, dollar_risk, share_risk, shares,
    )
    return shares


# ---------------------------------------------------------------------------
# 2. Stop-loss price
# ---------------------------------------------------------------------------

def calculate_stop_loss(
    entry_price: float,
    stop_loss_pct: float = None,
) -> float:
    """
    Calculate the hard stop-loss price below entry.

    Formula: stop_loss_price = entry_price * (1 - stop_loss_pct)

    Args:
        entry_price (float): Entry price per share.
        stop_loss_pct (float): Fraction below entry to place the stop.
                               Defaults to config.STOP_LOSS_PCT.

    Returns:
        float: Stop-loss price, rounded to 2 decimal places.
    """
    pct = stop_loss_pct if stop_loss_pct is not None else config.STOP_LOSS_PCT
    stop = round(entry_price * (1.0 - pct), 2)
    logger.info("Stop-loss: entry=%.2f pct=%.2f%% → stop=%.2f", entry_price, pct * 100, stop)
    return stop


# ---------------------------------------------------------------------------
# 3. Take-profit price
# ---------------------------------------------------------------------------

def calculate_take_profit(
    entry_price: float,
    take_profit_pct: float = None,
) -> float:
    """
    Calculate the take-profit target above entry.

    Formula: take_profit_price = entry_price * (1 + take_profit_pct)

    Args:
        entry_price (float): Entry price per share.
        take_profit_pct (float): Fraction above entry for the target.
                                 Defaults to config.TAKE_PROFIT_PCT.

    Returns:
        float: Take-profit price, rounded to 2 decimal places.
    """
    pct = take_profit_pct if take_profit_pct is not None else config.TAKE_PROFIT_PCT
    target = round(entry_price * (1.0 + pct), 2)
    logger.info("Take-profit: entry=%.2f pct=%.2f%% → target=%.2f", entry_price, pct * 100, target)
    return target


# ---------------------------------------------------------------------------
# 4. Daily loss limit check
# ---------------------------------------------------------------------------

def check_daily_loss_limit(
    portfolio_open_value: float,
    portfolio_current_value: float,
    max_daily_loss_pct: float = None,
) -> bool:
    """
    Check whether the daily loss limit has been breached.

    If the portfolio is down more than `max_daily_loss_pct` from its
    opening value, all trading should be halted for the remainder of
    the session.

    Args:
        portfolio_open_value (float): Portfolio equity at market open.
        portfolio_current_value (float): Current portfolio equity.
        max_daily_loss_pct (float): Maximum allowable daily drawdown.
                                    Defaults to config.MAX_DAILY_LOSS_PCT.

    Returns:
        bool: True if the daily loss limit is breached (halt trading),
              False if within acceptable range (trading may continue).

    Side effects:
        Logs a WARNING if the limit is breached.
    """
    pct = max_daily_loss_pct if max_daily_loss_pct is not None else config.MAX_DAILY_LOSS_PCT

    if portfolio_open_value <= 0:
        logger.error("portfolio_open_value must be > 0; got %.2f", portfolio_open_value)
        return True  # Fail safe: halt trading on bad data

    daily_pnl_pct = (portfolio_current_value - portfolio_open_value) / portfolio_open_value

    if daily_pnl_pct <= -pct:
        logger.warning(
            "DAILY LOSS LIMIT BREACHED: portfolio down %.2f%% (limit %.2f%%). "
            "Halting all trading for the session.",
            abs(daily_pnl_pct) * 100, pct * 100,
        )
        return True

    logger.info(
        "Daily P&L: %.2f%% (limit -%.2f%%) — within bounds.",
        daily_pnl_pct * 100, pct * 100,
    )
    return False


# ---------------------------------------------------------------------------
# 5. Max open positions check
# ---------------------------------------------------------------------------

def check_max_positions(
    current_positions: int,
    max_positions: int = None,
) -> bool:
    """
    Check whether the maximum number of open positions has been reached.

    Args:
        current_positions (int): Number of currently open positions.
        max_positions (int): Maximum allowed open positions.
                             Defaults to config.MAX_POSITIONS.

    Returns:
        bool: True if at capacity (cannot open new positions),
              False if more positions can be opened.

    Side effects:
        Logs a WARNING if at capacity.
    """
    limit = max_positions if max_positions is not None else config.MAX_POSITIONS

    if current_positions >= limit:
        logger.warning(
            "Max positions reached: %d / %d. Cannot open new positions.",
            current_positions, limit,
        )
        return True

    logger.info("Open positions: %d / %d — capacity available.", current_positions, limit)
    return False


# ---------------------------------------------------------------------------
# Master trade approval
# ---------------------------------------------------------------------------

def evaluate_trade(
    ticker: str,
    entry_price: float,
    portfolio_value: float,
    portfolio_open_value: float,
    current_positions: int,
) -> TradeParams:
    """
    Run all risk checks and compute trade parameters for a proposed entry.

    This is the single entry point for risk management during live trading.
    Call this BEFORE submitting any order. Only submit if `result.approved`
    is True and `result.shares > 0`.

    Checks performed (in order; first failure rejects the trade):
      1. Daily loss limit
      2. Max open positions
      3. Position sizing (rejects if shares == 0)

    Args:
        ticker (str): Stock symbol.
        entry_price (float): Proposed entry price.
        portfolio_value (float): Current total portfolio equity.
        portfolio_open_value (float): Portfolio equity at session open.
        current_positions (int): Number of currently open positions.

    Returns:
        TradeParams: Complete trade parameters including approval status.

    Side effects:
        Logs risk check results.
    """
    # --- 1. Daily loss limit ---
    if check_daily_loss_limit(portfolio_open_value, portfolio_value):
        return TradeParams(
            ticker=ticker,
            shares=0,
            entry_price=entry_price,
            stop_loss_price=0.0,
            take_profit_price=0.0,
            dollar_risk=0.0,
            approved=False,
            rejection_reason="Daily loss limit breached — trading halted.",
        )

    # --- 2. Max positions ---
    if check_max_positions(current_positions):
        return TradeParams(
            ticker=ticker,
            shares=0,
            entry_price=entry_price,
            stop_loss_price=0.0,
            take_profit_price=0.0,
            dollar_risk=0.0,
            approved=False,
            rejection_reason=f"Max positions ({config.MAX_POSITIONS}) already open.",
        )

    # --- 3. Compute levels ---
    stop_loss_price  = calculate_stop_loss(entry_price)
    take_profit_price = calculate_take_profit(entry_price)
    shares = calculate_position_size(portfolio_value, entry_price, stop_loss_price)

    if shares == 0:
        return TradeParams(
            ticker=ticker,
            shares=0,
            entry_price=entry_price,
            stop_loss_price=stop_loss_price,
            take_profit_price=take_profit_price,
            dollar_risk=0.0,
            approved=False,
            rejection_reason="Calculated share count is 0 (check stop-loss and portfolio size).",
        )

    dollar_risk = shares * (entry_price - stop_loss_price)

    logger.info(
        "[%s] Trade APPROVED: %d shares @ %.2f | stop=%.2f | target=%.2f | risk=$%.2f",
        ticker, shares, entry_price, stop_loss_price, take_profit_price, dollar_risk,
    )

    return TradeParams(
        ticker=ticker,
        shares=shares,
        entry_price=entry_price,
        stop_loss_price=stop_loss_price,
        take_profit_price=take_profit_price,
        dollar_risk=dollar_risk,
        approved=True,
    )
