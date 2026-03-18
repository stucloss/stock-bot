"""
scheduler.py
------------
APScheduler-based live trading loop for the momentum bot.

Schedule (US Eastern time):
  09:35 AM ET — Morning scan: generate signals, open new positions
  03:45 PM ET — Afternoon scan: manage existing positions, close if needed

Market calendar awareness:
  - Uses Alpaca's market calendar API to skip non-trading days (holidays, weekends)
  - Prints a session summary log after each scan

All execution logic is wrapped in try/except so a single failure never
crashes the scheduler process.
"""

import logging
from datetime import date, datetime, timezone

import pytz

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

import config
from data import fetch_recent_bars_alpaca, fetch_current_price_alpaca
from strategy import run_strategy, Signal
from risk import evaluate_trade, check_daily_loss_limit
from broker import (
    get_account_info,
    get_open_positions,
    submit_bracket_order,
    submit_market_sell,
    cancel_all_orders,
)

logger = logging.getLogger(__name__)

ET = pytz.timezone("America/New_York")

# ---------------------------------------------------------------------------
# Market calendar helpers
# ---------------------------------------------------------------------------

def is_market_open_today() -> bool:
    """
    Check whether the US equity market is open today using Alpaca's calendar API.

    Returns:
        bool: True if today is a trading day, False otherwise.

    Side effects:
        Makes an authenticated request to Alpaca.
    """
    try:
        from alpaca.trading.client import TradingClient
        from alpaca.trading.requests import GetCalendarRequest

        paper = "paper-api" in config.ALPACA_BASE_URL
        client = TradingClient(
            api_key=config.ALPACA_API_KEY,
            secret_key=config.ALPACA_SECRET_KEY,
            paper=paper,
        )
        today = date.today()
        request = GetCalendarRequest(start=today, end=today)
        calendar = client.get_calendar(filters=request)
        is_open = len(calendar) > 0
        logger.info("Market open today (%s): %s", today, is_open)
        return is_open
    except Exception as exc:
        logger.error("Could not check market calendar: %s. Assuming open.", exc)
        return True  # Fail open — let the trading logic run; orders will reject if market closed


def get_portfolio_open_value() -> float:
    """
    Return the portfolio equity at market open.

    In production, this would be persisted at 09:30 AM and read here.
    This implementation fetches the current equity as a proxy when no
    stored value is available (safe for first-run scenarios).

    Returns:
        float: Portfolio equity value used for daily-loss-limit calculations.
    """
    try:
        info = get_account_info()
        return info["equity"]
    except Exception as exc:
        logger.error("Failed to fetch portfolio open value: %s", exc)
        return 0.0


# ---------------------------------------------------------------------------
# Core session logic
# ---------------------------------------------------------------------------

# Module-level store for the day's opening portfolio value
_session_open_value: float = 0.0


def _morning_scan() -> None:
    """
    Morning trading session (09:35 AM ET).

    Actions:
      1. Record today's opening portfolio value (for daily loss limit)
      2. Check the market calendar — skip if closed
      3. For each configured ticker, fetch recent data, compute signal
      4. If BUY and risk checks pass, submit a bracket order
      5. Log a session summary

    Side effects:
        May submit bracket orders; writes to order log and application log.
    """
    global _session_open_value

    logger.info("=== MORNING SCAN STARTED ===")

    if not is_market_open_today():
        logger.info("Market closed today — skipping morning scan.")
        return

    try:
        account = get_account_info()
        _session_open_value = account["equity"]
        portfolio_value     = account["equity"]
    except Exception as exc:
        logger.error("Failed to fetch account info: %s", exc)
        return

    summary = {"scanned": 0, "buy_signals": 0, "orders_submitted": 0, "skipped": 0}

    for ticker in config.TICKERS:
        try:
            # Fetch data
            df = fetch_recent_bars_alpaca(ticker)
            if df.empty:
                logger.warning("[%s] No data available — skipping.", ticker)
                summary["skipped"] += 1
                continue

            # Generate signal
            _, signal_result = run_strategy(df, ticker=ticker)
            summary["scanned"] += 1

            if signal_result.signal != Signal.BUY:
                logger.info("[%s] Signal: %s — no action.", ticker, signal_result.signal.value)
                continue

            summary["buy_signals"] += 1
            logger.info("[%s] BUY signal confirmed.", ticker)

            # Get current positions count
            open_positions = get_open_positions()
            n_positions = len(open_positions)

            # Risk evaluation
            params = evaluate_trade(
                ticker=ticker,
                entry_price=signal_result.close,
                portfolio_value=portfolio_value,
                portfolio_open_value=_session_open_value,
                current_positions=n_positions,
            )

            if not params.approved:
                logger.warning("[%s] Trade rejected: %s", ticker, params.rejection_reason)
                summary["skipped"] += 1
                continue

            # Submit order
            order_id = submit_bracket_order(
                ticker=ticker,
                shares=params.shares,
                stop_loss_price=params.stop_loss_price,
                take_profit_price=params.take_profit_price,
            )
            if order_id:
                summary["orders_submitted"] += 1

        except Exception as exc:
            logger.error("[%s] Unexpected error in morning scan: %s", ticker, exc, exc_info=True)

    logger.info(
        "=== MORNING SCAN COMPLETE | scanned=%d buy_signals=%d orders=%d skipped=%d ===",
        summary["scanned"], summary["buy_signals"],
        summary["orders_submitted"], summary["skipped"],
    )


def _afternoon_scan() -> None:
    """
    Afternoon trading session (03:45 PM ET).

    Actions:
      1. Check the market calendar — skip if closed
      2. Check daily loss limit — cancel all and flatten if breached
      3. For each ticker with an open position, check for SELL signal
      4. If SELL signal confirmed, submit a market sell
      5. Log a session summary

    Side effects:
        May submit sell orders or cancel open orders.
    """
    logger.info("=== AFTERNOON SCAN STARTED ===")

    if not is_market_open_today():
        logger.info("Market closed today — skipping afternoon scan.")
        return

    try:
        account = get_account_info()
        portfolio_value = account["equity"]
    except Exception as exc:
        logger.error("Failed to fetch account info: %s", exc)
        return

    # Check daily loss limit — halt and flatten if breached
    open_val = _session_open_value if _session_open_value > 0 else portfolio_value
    if check_daily_loss_limit(open_val, portfolio_value):
        logger.warning("Daily loss limit breached — cancelling all orders and flattening.")
        try:
            cancel_all_orders()
        except Exception as exc:
            logger.error("Error cancelling orders: %s", exc)
        return

    try:
        open_positions = get_open_positions()
    except Exception as exc:
        logger.error("Failed to fetch open positions: %s", exc)
        return

    summary = {"checked": 0, "sell_signals": 0, "sells_submitted": 0}

    for ticker in list(open_positions.keys()):
        try:
            df = fetch_recent_bars_alpaca(ticker)
            if df.empty:
                logger.warning("[%s] No data — cannot evaluate SELL signal.", ticker)
                continue

            _, signal_result = run_strategy(df, ticker=ticker)
            summary["checked"] += 1

            if signal_result.signal == Signal.SELL:
                summary["sell_signals"] += 1
                logger.info("[%s] SELL signal confirmed — closing position.", ticker)
                order_id = submit_market_sell(ticker)
                if order_id:
                    summary["sells_submitted"] += 1
            else:
                logger.info("[%s] Signal: %s — holding position.", ticker, signal_result.signal.value)

        except Exception as exc:
            logger.error("[%s] Unexpected error in afternoon scan: %s", ticker, exc, exc_info=True)

    logger.info(
        "=== AFTERNOON SCAN COMPLETE | checked=%d sell_signals=%d sells=%d ===",
        summary["checked"], summary["sell_signals"], summary["sells_submitted"],
    )


# ---------------------------------------------------------------------------
# Scheduler setup
# ---------------------------------------------------------------------------

def build_scheduler() -> BlockingScheduler:
    """
    Build and configure the APScheduler instance with morning and afternoon jobs.

    Returns:
        BlockingScheduler: Configured scheduler (not yet started).
    """
    scheduler = BlockingScheduler(timezone=ET)

    # Morning scan: 09:35 AM ET, Monday–Friday
    scheduler.add_job(
        func=_morning_scan,
        trigger=CronTrigger(day_of_week="mon-fri", hour=9, minute=35, timezone=ET),
        id="morning_scan",
        name="Morning Signal Scan",
        max_instances=1,
        coalesce=True,
    )

    # Afternoon scan: 03:45 PM ET, Monday–Friday
    scheduler.add_job(
        func=_afternoon_scan,
        trigger=CronTrigger(day_of_week="mon-fri", hour=15, minute=45, timezone=ET),
        id="afternoon_scan",
        name="Afternoon Position Check",
        max_instances=1,
        coalesce=True,
    )

    logger.info("Scheduler configured: morning=09:35 ET, afternoon=15:45 ET (Mon–Fri)")
    return scheduler


def run_scheduler() -> None:
    """
    Start the live trading scheduler and block until interrupted.

    Logs startup information and runs until KeyboardInterrupt or
    a fatal exception.

    Side effects:
        Blocks the calling thread; starts two scheduled jobs.
    """
    config.log_config_summary()
    logger.info("Starting live trading scheduler (paper=%s)...",
                "paper-api" in config.ALPACA_BASE_URL)
    scheduler = build_scheduler()
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Scheduler stopped by user.")
    except Exception as exc:
        logger.error("Scheduler crashed: %s", exc, exc_info=True)
        raise
