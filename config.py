"""
config.py
---------
Central configuration loader for the momentum trading bot.
Reads all parameters from environment variables (via .env file).
Provides typed, validated config values to all other modules.
No API keys or secrets are hardcoded here.
"""

import os
import logging
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


def _get_env(key: str, default=None, cast=str, required=False):
    """
    Fetch an environment variable, optionally casting it to a type.

    Args:
        key (str): Environment variable name.
        default: Default value if not set.
        cast (type): Type to cast the value to (e.g. float, int).
        required (bool): If True, raise an error when missing.

    Returns:
        The environment variable value cast to `cast`, or `default`.

    Raises:
        EnvironmentError: If `required=True` and the variable is not set.
    """
    value = os.getenv(key)
    if value is None:
        if required:
            raise EnvironmentError(f"Required environment variable '{key}' is not set.")
        return default
    try:
        return cast(value)
    except (ValueError, TypeError) as e:
        logger.error("Failed to cast env var '%s'='%s' to %s: %s", key, value, cast, e)
        if default is not None:
            return default
        raise


# ---------------------------------------------------------------------------
# Alpaca Credentials
# ---------------------------------------------------------------------------
ALPACA_API_KEY: str = _get_env("ALPACA_API_KEY", required=True)
ALPACA_SECRET_KEY: str = _get_env("ALPACA_SECRET_KEY", required=True)
ALPACA_BASE_URL: str = _get_env(
    "ALPACA_BASE_URL", default="https://paper-api.alpaca.markets"
)

# ---------------------------------------------------------------------------
# Universe
# ---------------------------------------------------------------------------
_tickers_raw: str = _get_env("TICKERS", default="AAPL,MSFT,NVDA,TSLA,GOOGL")
TICKERS: list[str] = [t.strip().upper() for t in _tickers_raw.split(",") if t.strip()]

# ---------------------------------------------------------------------------
# Strategy Parameters
# ---------------------------------------------------------------------------
LOOKBACK_DAYS: int = _get_env("LOOKBACK_DAYS", default=20, cast=int)
SMA_SHORT: int = _get_env("SMA_SHORT", default=10, cast=int)
SMA_LONG: int = _get_env("SMA_LONG", default=50, cast=int)
MOMENTUM_THRESHOLD: float = _get_env("MOMENTUM_THRESHOLD", default=0.05, cast=float)

# ---------------------------------------------------------------------------
# Risk Parameters
# ---------------------------------------------------------------------------
MAX_RISK_PER_TRADE: float = _get_env("MAX_RISK_PER_TRADE", default=0.01, cast=float)
STOP_LOSS_PCT: float = _get_env("STOP_LOSS_PCT", default=0.02, cast=float)
TAKE_PROFIT_PCT: float = _get_env("TAKE_PROFIT_PCT", default=0.06, cast=float)
MAX_DAILY_LOSS_PCT: float = _get_env("MAX_DAILY_LOSS_PCT", default=0.03, cast=float)
MAX_POSITIONS: int = _get_env("MAX_POSITIONS", default=5, cast=int)

# ---------------------------------------------------------------------------
# Backtest Defaults
# ---------------------------------------------------------------------------
BACKTEST_START: str = _get_env("BACKTEST_START", default="2022-01-01")
BACKTEST_END: str = _get_env("BACKTEST_END", default="2024-01-01")
INITIAL_CASH: float = _get_env("INITIAL_CASH", default=100_000.0, cast=float)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOG_LEVEL: str = _get_env("LOG_LEVEL", default="INFO").upper()
LOG_FILE: str = _get_env("LOG_FILE", default="trading_bot.log")


def log_config_summary() -> None:
    """
    Log a summary of the active configuration at INFO level.
    Masks secret values to avoid leaking credentials.

    Side effects:
        Writes to the root logger.
    """
    logger.info("=== Configuration Summary ===")
    logger.info("Alpaca URL     : %s", ALPACA_BASE_URL)
    logger.info("API Key        : %s***", ALPACA_API_KEY[:4] if ALPACA_API_KEY else "UNSET")
    logger.info("Tickers        : %s", TICKERS)
    logger.info("Lookback       : %d days", LOOKBACK_DAYS)
    logger.info("SMA Short/Long : %d / %d", SMA_SHORT, SMA_LONG)
    logger.info("Momentum Thresh: %.2f%%", MOMENTUM_THRESHOLD * 100)
    logger.info("Max Risk/Trade : %.2f%%", MAX_RISK_PER_TRADE * 100)
    logger.info("Stop Loss      : %.2f%%", STOP_LOSS_PCT * 100)
    logger.info("Take Profit    : %.2f%%", TAKE_PROFIT_PCT * 100)
    logger.info("Max Daily Loss : %.2f%%", MAX_DAILY_LOSS_PCT * 100)
    logger.info("Max Positions  : %d", MAX_POSITIONS)
    logger.info("=============================")
