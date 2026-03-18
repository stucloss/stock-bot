"""
strategy.py
-----------
Pure momentum signal logic for the trading bot.

Signal rules (all must be True on TWO consecutive bars before triggering):
  BUY  : ROC > MOMENTUM_THRESHOLD  AND  close > SMA_long  AND  SMA_short > SMA_long
  SELL : ROC < 0  OR  SMA_short crosses below SMA_long

Indicators used:
  - Rate of Change (ROC)  : (close_t - close_{t-n}) / close_{t-n}
  - Simple Moving Average : rolling mean over configurable windows

No ML libraries. Pure pandas / numpy only.
All parameters come from config.py.
"""

import logging
from dataclasses import dataclass
from enum import Enum

import numpy as np
import pandas as pd

import config

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------

class Signal(Enum):
    """Possible signal states emitted by the strategy."""
    BUY  = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


@dataclass(frozen=True)
class SignalResult:
    """
    Result produced by the strategy for a single ticker on the latest bar.

    Attributes:
        ticker (str): Stock symbol.
        signal (Signal): BUY, SELL, or HOLD.
        close (float): Latest closing price used for signal generation.
        roc (float): Rate-of-change value on the last bar.
        sma_short (float): Short-window SMA on the last bar.
        sma_long (float): Long-window SMA on the last bar.
        consecutive_bars (int): How many consecutive bars the buy/sell
                                  condition was True (must be >= 2 to fire).
    """
    ticker: str
    signal: Signal
    close: float
    roc: float
    sma_short: float
    sma_long: float
    consecutive_bars: int


# ---------------------------------------------------------------------------
# Indicator helpers
# ---------------------------------------------------------------------------

def compute_roc(close: pd.Series, lookback: int) -> pd.Series:
    """
    Compute the Rate of Change (ROC) over `lookback` periods.

    Formula: (close_t - close_{t-lookback}) / close_{t-lookback}

    Args:
        close (pd.Series): Series of closing prices.
        lookback (int): Number of periods to look back.

    Returns:
        pd.Series: ROC values (float); NaN for the first `lookback` rows.
    """
    return close.pct_change(periods=lookback)


def compute_sma(close: pd.Series, window: int) -> pd.Series:
    """
    Compute a Simple Moving Average over `window` periods.

    Args:
        close (pd.Series): Series of closing prices.
        window (int): Rolling window size.

    Returns:
        pd.Series: SMA values; NaN for the first `window - 1` rows.
    """
    return close.rolling(window=window, min_periods=window).mean()


def add_indicators(
    df: pd.DataFrame,
    lookback: int = None,
    sma_short: int = None,
    sma_long: int = None,
) -> pd.DataFrame:
    """
    Attach ROC and SMA indicator columns to an OHLCV DataFrame in-place.

    Args:
        df (pd.DataFrame): DataFrame with at least a "Close" column.
        lookback (int): ROC lookback window; defaults to config.LOOKBACK_DAYS.
        sma_short (int): Short SMA window; defaults to config.SMA_SHORT.
        sma_long (int): Long SMA window; defaults to config.SMA_LONG.

    Returns:
        pd.DataFrame: The same DataFrame with added columns:
                      "roc", "sma_short", "sma_long".

    Raises:
        ValueError: If "Close" column is missing.
    """
    if "Close" not in df.columns:
        raise ValueError("DataFrame must contain a 'Close' column.")

    lookback  = lookback  or config.LOOKBACK_DAYS
    sma_short = sma_short or config.SMA_SHORT
    sma_long  = sma_long  or config.SMA_LONG

    df = df.copy()
    df["roc"]       = compute_roc(df["Close"], lookback)
    df["sma_short"] = compute_sma(df["Close"], sma_short)
    df["sma_long"]  = compute_sma(df["Close"], sma_long)
    return df


# ---------------------------------------------------------------------------
# Signal generation
# ---------------------------------------------------------------------------

def _count_consecutive_condition(series: pd.Series) -> pd.Series:
    """
    For each position in a boolean series, count how many consecutive
    True values end at (and include) that position.

    Example: [F, T, T, T, F, T] → [0, 1, 2, 3, 0, 1]

    Args:
        series (pd.Series): Boolean series.

    Returns:
        pd.Series: Integer series with consecutive-True counts.
    """
    result = np.zeros(len(series), dtype=int)
    for i in range(len(series)):
        if series.iloc[i]:
            result[i] = result[i - 1] + 1 if i > 0 else 1
        else:
            result[i] = 0
    return pd.Series(result, index=series.index)


def generate_signals(
    df: pd.DataFrame,
    ticker: str = "UNKNOWN",
    momentum_threshold: float = None,
    confirmation_bars: int = 2,
) -> pd.DataFrame:
    """
    Apply the momentum strategy to a full OHLCV+indicators DataFrame.

    Adds a "signal" column (values: "BUY", "SELL", "HOLD") to the DataFrame.

    Signal rules (must hold for `confirmation_bars` consecutive bars):
      BUY  : roc > threshold  AND  close > sma_long  AND  sma_short > sma_long
      SELL : roc < 0          OR   sma_short < sma_long  (crosses below)

    Args:
        df (pd.DataFrame): DataFrame with columns "Close", "roc",
                           "sma_short", "sma_long".
        ticker (str): Ticker label used in log messages.
        momentum_threshold (float): Minimum ROC to trigger buy.
                                    Defaults to config.MOMENTUM_THRESHOLD.
        confirmation_bars (int): How many consecutive bars the condition
                                 must hold before a signal fires (default 2).

    Returns:
        pd.DataFrame: Copy of `df` with added "signal" column.
    """
    threshold = momentum_threshold if momentum_threshold is not None else config.MOMENTUM_THRESHOLD

    df = df.copy()

    # --- raw conditions ---
    buy_cond = (
        (df["roc"] > threshold)
        & (df["Close"] > df["sma_long"])
        & (df["sma_short"] > df["sma_long"])
    )
    sell_cond = (df["roc"] < 0) | (df["sma_short"] < df["sma_long"])

    # --- consecutive-bar confirmation ---
    buy_consec  = _count_consecutive_condition(buy_cond)
    sell_consec = _count_consecutive_condition(sell_cond)

    confirmed_buy  = buy_consec  >= confirmation_bars
    confirmed_sell = sell_consec >= confirmation_bars

    # Assign signals; SELL takes priority over BUY if both are true
    signals = pd.Series("HOLD", index=df.index)
    signals[confirmed_buy]  = "BUY"
    signals[confirmed_sell] = "SELL"   # overrides BUY

    df["signal"]      = signals
    df["buy_consec"]  = buy_consec
    df["sell_consec"] = sell_consec

    buy_count  = (df["signal"] == "BUY").sum()
    sell_count = (df["signal"] == "SELL").sum()
    logger.info("[%s] Signals generated — BUY: %d, SELL: %d, HOLD: %d",
                ticker, buy_count, sell_count, len(df) - buy_count - sell_count)
    return df


def get_latest_signal(
    df: pd.DataFrame,
    ticker: str = "UNKNOWN",
) -> SignalResult:
    """
    Extract the signal from the most recent (last) bar of a signal DataFrame.

    Requires `df` to already have indicator and "signal" columns (i.e., call
    `add_indicators` then `generate_signals` first).

    Args:
        df (pd.DataFrame): DataFrame returned by `generate_signals`.
        ticker (str): Stock symbol for the result object.

    Returns:
        SignalResult: Signal, indicator values, and metadata for the last bar.

    Raises:
        ValueError: If required columns are missing or DataFrame is empty.
    """
    required = {"Close", "roc", "sma_short", "sma_long", "signal", "buy_consec", "sell_consec"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"DataFrame missing columns: {missing}")
    if df.empty:
        raise ValueError("DataFrame is empty — cannot extract signal.")

    last = df.iloc[-1]
    signal_str = last["signal"]
    signal = Signal[signal_str]

    # Consecutive bars for the active direction
    consec = int(last["buy_consec"]) if signal == Signal.BUY else int(last["sell_consec"])

    result = SignalResult(
        ticker=ticker,
        signal=signal,
        close=float(last["Close"]),
        roc=float(last["roc"]) if not pd.isna(last["roc"]) else 0.0,
        sma_short=float(last["sma_short"]) if not pd.isna(last["sma_short"]) else 0.0,
        sma_long=float(last["sma_long"]) if not pd.isna(last["sma_long"]) else 0.0,
        consecutive_bars=consec,
    )
    logger.info(
        "[%s] Latest signal: %s | close=%.2f roc=%.2f%% sma_s=%.2f sma_l=%.2f consec=%d",
        ticker, result.signal.value, result.close,
        result.roc * 100, result.sma_short, result.sma_long, result.consecutive_bars,
    )
    return result


def run_strategy(
    df: pd.DataFrame,
    ticker: str = "UNKNOWN",
) -> tuple[pd.DataFrame, SignalResult]:
    """
    Convenience wrapper: compute indicators, generate signals, return both
    the full annotated DataFrame and the latest SignalResult.

    Args:
        df (pd.DataFrame): Raw OHLCV DataFrame with a "Close" column.
        ticker (str): Stock symbol.

    Returns:
        tuple[pd.DataFrame, SignalResult]:
            - Full DataFrame with indicator and signal columns.
            - SignalResult for the most recent bar.
    """
    df = add_indicators(df)
    df = generate_signals(df, ticker=ticker)
    result = get_latest_signal(df, ticker=ticker)
    return df, result
