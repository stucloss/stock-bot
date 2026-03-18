"""
data.py
-------
Unified data-fetching layer for the momentum trading bot.

- Historical data: fetched via yfinance (used in backtesting and signal warm-up).
- Live data: fetched via the Alpaca Markets data API (used during live trading).

All functions return a pandas DataFrame with columns:
    Open, High, Low, Close, Volume
indexed by a tz-aware (UTC) DatetimeIndex.
"""

import logging
from datetime import datetime, timedelta, timezone

import pandas as pd
import yfinance as yf

import config

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Historical data (yfinance)
# ---------------------------------------------------------------------------

def fetch_historical(
    ticker: str,
    start: str,
    end: str,
    interval: str = "1d",
) -> pd.DataFrame:
    """
    Fetch OHLCV data from Yahoo Finance for a single ticker.

    Args:
        ticker (str): Stock symbol, e.g. "AAPL".
        start (str): Start date in "YYYY-MM-DD" format.
        end (str): End date in "YYYY-MM-DD" format.
        interval (str): Bar interval; default "1d" (daily).

    Returns:
        pd.DataFrame: OHLCV DataFrame with a UTC DatetimeIndex.
                      Returns an empty DataFrame if download fails.

    Side effects:
        Logs download progress and errors.
    """
    logger.info("Fetching historical data for %s from %s to %s", ticker, start, end)
    try:
        df = yf.download(
            ticker,
            start=start,
            end=end,
            interval=interval,
            auto_adjust=True,
            progress=False,
        )
    except Exception as exc:
        logger.error("yfinance download failed for %s: %s", ticker, exc)
        return pd.DataFrame()

    if df.empty:
        logger.warning("No data returned for %s (%s – %s)", ticker, start, end)
        return df

    # Flatten MultiIndex columns if present (yfinance >= 0.2 returns them)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)

    # Normalise column names to Title Case
    df.columns = [c.title() for c in df.columns]

    # Ensure UTC timezone
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    else:
        df.index = df.index.tz_convert("UTC")

    df.dropna(inplace=True)
    logger.info("Retrieved %d bars for %s", len(df), ticker)
    return df


def fetch_multiple_historical(
    tickers: list[str],
    start: str,
    end: str,
    interval: str = "1d",
) -> dict[str, pd.DataFrame]:
    """
    Fetch historical OHLCV data for multiple tickers.

    Args:
        tickers (list[str]): List of stock symbols.
        start (str): Start date in "YYYY-MM-DD" format.
        end (str): End date in "YYYY-MM-DD" format.
        interval (str): Bar interval; default "1d".

    Returns:
        dict[str, pd.DataFrame]: Mapping of ticker → OHLCV DataFrame.
                                  Tickers with no data are omitted.
    """
    result: dict[str, pd.DataFrame] = {}
    for ticker in tickers:
        df = fetch_historical(ticker, start, end, interval)
        if not df.empty:
            result[ticker] = df
    logger.info("Fetched data for %d / %d tickers", len(result), len(tickers))
    return result


# ---------------------------------------------------------------------------
# Live / recent data (Alpaca)
# ---------------------------------------------------------------------------

def fetch_recent_bars_alpaca(
    ticker: str,
    lookback_days: int = None,
) -> pd.DataFrame:
    """
    Fetch recent daily bars from the Alpaca data API.

    Used during live trading to compute signals on the latest data
    without relying on yfinance (which may lag by one day).

    Args:
        ticker (str): Stock symbol, e.g. "AAPL".
        lookback_days (int): Number of calendar days to look back.
                             Defaults to config.LOOKBACK_DAYS + config.SMA_LONG + 10
                             to ensure enough bars for all indicators.

    Returns:
        pd.DataFrame: OHLCV DataFrame with a UTC DatetimeIndex.
                      Returns an empty DataFrame on failure.

    Side effects:
        Makes authenticated requests to Alpaca; logs errors.
    """
    try:
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame
    except ImportError:
        logger.error("alpaca-py is not installed. Run: pip install alpaca-py")
        return pd.DataFrame()

    if lookback_days is None:
        lookback_days = config.LOOKBACK_DAYS + config.SMA_LONG + 10

    end_dt = datetime.now(tz=timezone.utc)
    start_dt = end_dt - timedelta(days=lookback_days)

    try:
        client = StockHistoricalDataClient(
            api_key=config.ALPACA_API_KEY,
            secret_key=config.ALPACA_SECRET_KEY,
        )
        request = StockBarsRequest(
            symbol_or_symbols=ticker,
            timeframe=TimeFrame.Day,
            start=start_dt,
            end=end_dt,
        )
        bars = client.get_stock_bars(request)
        df = bars.df

        if df.empty:
            logger.warning("Alpaca returned no bars for %s", ticker)
            return df

        # Alpaca returns a MultiIndex (symbol, timestamp); drop symbol level
        if isinstance(df.index, pd.MultiIndex):
            df = df.xs(ticker, level="symbol")

        df.index = pd.to_datetime(df.index, utc=True)
        df.columns = [c.title() for c in df.columns]
        df.rename(columns={"Vwap": "Vwap", "Trade_Count": "Trade_Count"}, inplace=True)

        # Keep only standard OHLCV columns
        ohlcv_cols = [c for c in ["Open", "High", "Low", "Close", "Volume"] if c in df.columns]
        df = df[ohlcv_cols].dropna()

        logger.info("Alpaca returned %d bars for %s", len(df), ticker)
        return df

    except Exception as exc:
        logger.error("Alpaca bar fetch failed for %s: %s", ticker, exc)
        return pd.DataFrame()


def fetch_current_price_alpaca(ticker: str) -> float | None:
    """
    Fetch the latest trade price for a ticker from Alpaca.

    Args:
        ticker (str): Stock symbol.

    Returns:
        float | None: Latest price, or None if the request fails.

    Side effects:
        Makes an authenticated request to Alpaca.
    """
    try:
        from alpaca.data.historical import StockHistoricalDataClient
        from alpaca.data.requests import StockLatestTradeRequest
    except ImportError:
        logger.error("alpaca-py is not installed.")
        return None

    try:
        client = StockHistoricalDataClient(
            api_key=config.ALPACA_API_KEY,
            secret_key=config.ALPACA_SECRET_KEY,
        )
        request = StockLatestTradeRequest(symbol_or_symbols=ticker)
        trade = client.get_stock_latest_trade(request)
        price = trade[ticker].price
        logger.info("Latest price for %s: %.2f", ticker, price)
        return float(price)
    except Exception as exc:
        logger.error("Failed to fetch latest price for %s: %s", ticker, exc)
        return None
