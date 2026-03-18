"""
backtest.py
-----------
Backtrader-based backtesting engine for the momentum strategy.

Usage:
    python main.py --mode backtest --tickers AAPL MSFT --start 2022-01-01 --end 2024-01-01

What it does:
  - Loads historical OHLCV data via yfinance for each ticker
  - Runs the momentum strategy (ROC + dual SMA + confirmation) over the date range
  - Outputs a tearsheet: Total Return, Sharpe Ratio, Max Drawdown, Win Rate
  - Saves a trade log to trades.csv
  - Plots an equity curve (saved to equity_curve.png if display is unavailable)
"""

import csv
import io
import logging
import os
from datetime import datetime

import backtrader as bt
import backtrader.analyzers as btanalyzers
import pandas as pd
import numpy as np

import config
from data import fetch_historical

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Backtrader data feed adapter
# ---------------------------------------------------------------------------

class PandasDataFeed(bt.feeds.PandasData):
    """
    Minimal Backtrader data feed wrapper for a standard OHLCV pandas DataFrame.

    Expects columns: Open, High, Low, Close, Volume
    with a DatetimeIndex.
    """
    params = (
        ("datetime", None),   # use index
        ("open",    "Open"),
        ("high",    "High"),
        ("low",     "Low"),
        ("close",   "Close"),
        ("volume",  "Volume"),
        ("openinterest", -1),
    )


# ---------------------------------------------------------------------------
# Backtrader strategy
# ---------------------------------------------------------------------------

class MomentumStrategy(bt.Strategy):
    """
    Momentum strategy for Backtrader.

    Mirrors the signal logic in strategy.py but implemented as a bt.Strategy
    so Backtrader can handle portfolio management, order lifecycle, and
    trade tracking natively.

    Parameters:
        lookback (int): ROC lookback window.
        sma_short (int): Short SMA window.
        sma_long (int): Long SMA window.
        momentum_threshold (float): Minimum ROC for BUY signal.
        stop_loss_pct (float): Stop-loss percentage below entry.
        take_profit_pct (float): Take-profit percentage above entry.
        max_risk_per_trade (float): Max fraction of portfolio to risk.
        max_positions (int): Max concurrent open positions.
        confirmation_bars (int): Consecutive bars before signal fires.
    """
    params = (
        ("lookback",            config.LOOKBACK_DAYS),
        ("sma_short",           config.SMA_SHORT),
        ("sma_long",            config.SMA_LONG),
        ("momentum_threshold",  config.MOMENTUM_THRESHOLD),
        ("stop_loss_pct",       config.STOP_LOSS_PCT),
        ("take_profit_pct",     config.TAKE_PROFIT_PCT),
        ("max_risk_per_trade",  config.MAX_RISK_PER_TRADE),
        ("max_positions",       config.MAX_POSITIONS),
        ("confirmation_bars",   2),
    )

    def __init__(self):
        """Initialise indicators for each data feed."""
        self.indicators = {}
        self.orders = {}       # ticker → current order
        self.stop_orders = {}  # ticker → stop order
        self.tp_orders = {}    # ticker → take-profit order
        self.entry_prices = {} # ticker → entry price
        self._buy_consec = {}  # ticker → consecutive buy bar count
        self._sell_consec = {} # ticker → consecutive sell bar count
        self.trade_log: list[dict] = []

        for data in self.datas:
            ticker = data._name
            close = data.close

            # Rate of Change
            roc = bt.indicators.ROC(close, period=self.p.lookback, plot=False)

            # Simple Moving Averages
            sma_s = bt.indicators.SMA(close, period=self.p.sma_short, plot=False)
            sma_l = bt.indicators.SMA(close, period=self.p.sma_long,  plot=False)

            self.indicators[ticker] = {
                "roc":   roc,
                "sma_s": sma_s,
                "sma_l": sma_l,
            }
            self.orders[ticker]    = None
            self._buy_consec[ticker]  = 0
            self._sell_consec[ticker] = 0

    def log(self, txt: str, dt=None) -> None:
        """Log a message with the current bar date."""
        dt = dt or self.datas[0].datetime.date(0)
        logger.debug("[%s] %s", dt, txt)

    def notify_order(self, order) -> None:
        """
        Called by Backtrader whenever an order status changes.
        Logs fills and clears the order reference.
        """
        ticker = order.data._name

        if order.status in (order.Submitted, order.Accepted):
            return

        if order.status == order.Completed:
            direction = "BUY" if order.isbuy() else "SELL"
            self.log(
                f"[{ticker}] {direction} EXECUTED @ {order.executed.price:.2f} "
                f"size={order.executed.size}"
            )
            if order.isbuy():
                self.entry_prices[ticker] = order.executed.price

        elif order.status in (order.Canceled, order.Margin, order.Rejected):
            self.log(f"[{ticker}] Order CANCELLED/REJECTED: {order.status}")

        self.orders[ticker] = None

    def notify_trade(self, trade) -> None:
        """Record closed trades for the trade log."""
        if not trade.isclosed:
            return
        ticker = trade.data._name
        self.trade_log.append({
            "ticker":       ticker,
            "open_date":    bt.num2date(trade.dtopen).strftime("%Y-%m-%d"),
            "close_date":   bt.num2date(trade.dtclose).strftime("%Y-%m-%d"),
            "pnl":          round(trade.pnl, 2),
            "pnl_net":      round(trade.pnlcomm, 2),
            "size":         trade.size,
        })

    def _open_position_count(self) -> int:
        """Return the number of data feeds with a non-zero position."""
        return sum(1 for d in self.datas if self.getposition(d).size > 0)

    def next(self) -> None:
        """Main strategy logic executed on each bar for every data feed."""
        for data in self.datas:
            ticker = data._name
            ind = self.indicators[ticker]

            # Skip if indicators are not yet ready
            if (
                np.isnan(ind["roc"][0])
                or np.isnan(ind["sma_s"][0])
                or np.isnan(ind["sma_l"][0])
            ):
                continue

            roc   = ind["roc"][0] / 100.0  # bt ROC returns percent form
            sma_s = ind["sma_s"][0]
            sma_l = ind["sma_l"][0]
            close = data.close[0]

            position = self.getposition(data)

            # ---- BUY condition ----
            buy_cond = (
                roc > self.p.momentum_threshold
                and close > sma_l
                and sma_s > sma_l
            )
            self._buy_consec[ticker]  = (self._buy_consec[ticker] + 1) if buy_cond else 0

            # ---- SELL condition ----
            sell_cond = (roc < 0) or (sma_s < sma_l)
            self._sell_consec[ticker] = (self._sell_consec[ticker] + 1) if sell_cond else 0

            confirmed_buy  = self._buy_consec[ticker]  >= self.p.confirmation_bars
            confirmed_sell = self._sell_consec[ticker] >= self.p.confirmation_bars

            # ---- Execute signals ----
            if position.size == 0:
                # Consider opening a position
                if confirmed_buy and self.orders[ticker] is None:
                    if self._open_position_count() >= self.p.max_positions:
                        continue

                    portfolio_val  = self.broker.getvalue()
                    stop_price     = round(close * (1.0 - self.p.stop_loss_pct), 2)
                    share_risk     = close - stop_price
                    if share_risk <= 0:
                        continue

                    dollar_risk = portfolio_val * self.p.max_risk_per_trade
                    size = int(dollar_risk / share_risk)
                    if size <= 0:
                        continue

                    take_profit_price = round(close * (1.0 + self.p.take_profit_pct), 2)

                    self.log(
                        f"[{ticker}] BUY signal | size={size} stop={stop_price} tp={take_profit_price}"
                    )
                    self.orders[ticker] = self.buy_bracket(
                        data=data,
                        size=size,
                        stopprice=stop_price,
                        limitprice=take_profit_price,
                    )

            else:
                # Consider closing an existing position
                if confirmed_sell and self.orders[ticker] is None:
                    self.log(f"[{ticker}] SELL signal — closing position")
                    self.orders[ticker] = self.sell(data=data, size=position.size)


# ---------------------------------------------------------------------------
# Tearsheet helpers
# ---------------------------------------------------------------------------

def _compute_win_rate(trade_log: list[dict]) -> float:
    """
    Compute the win rate from a list of closed trade dicts.

    Args:
        trade_log (list[dict]): Each dict has a "pnl" key.

    Returns:
        float: Win rate as a fraction (0.0 – 1.0); 0.0 if no trades.
    """
    if not trade_log:
        return 0.0
    wins = sum(1 for t in trade_log if t["pnl"] > 0)
    return wins / len(trade_log)


def _save_trade_log(trade_log: list[dict], filepath: str = "trades.csv") -> None:
    """
    Write the trade log to a CSV file.

    Args:
        trade_log (list[dict]): List of trade dicts from MomentumStrategy.
        filepath (str): Output CSV path.

    Side effects:
        Creates or overwrites `filepath`.
    """
    if not trade_log:
        logger.info("No trades to save.")
        return
    fieldnames = ["ticker", "open_date", "close_date", "pnl", "pnl_net", "size"]
    with open(filepath, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(trade_log)
    logger.info("Trade log saved to %s (%d trades)", filepath, len(trade_log))


# ---------------------------------------------------------------------------
# Main backtest runner
# ---------------------------------------------------------------------------

def run_backtest(
    tickers: list[str],
    start: str,
    end: str,
    initial_cash: float = None,
    trade_log_path: str = "trades.csv",
    plot: bool = True,
) -> dict:
    """
    Run a full backtest for the momentum strategy over historical data.

    Args:
        tickers (list[str]): List of stock symbols to trade.
        start (str): Start date "YYYY-MM-DD".
        end (str): End date "YYYY-MM-DD".
        initial_cash (float): Starting portfolio cash.
                              Defaults to config.INITIAL_CASH.
        trade_log_path (str): Path to save the trade log CSV.
        plot (bool): Whether to show/save the equity curve.

    Returns:
        dict: Tearsheet with keys:
              "total_return_pct", "sharpe_ratio", "max_drawdown_pct",
              "win_rate", "num_trades", "final_value".

    Side effects:
        Fetches data from yfinance; writes trades.csv and equity_curve.png.
    """
    cash = initial_cash or config.INITIAL_CASH
    logger.info("Starting backtest: %s to %s | tickers=%s | cash=$%.0f",
                start, end, tickers, cash)

    cerebro = bt.Cerebro()
    cerebro.broker.setcash(cash)
    cerebro.broker.setcommission(commission=0.001)  # 0.1% per side

    # Add analyzers
    cerebro.addanalyzer(btanalyzers.SharpeRatio, _name="sharpe",
                        riskfreerate=0.04, annualize=True, timeframe=bt.TimeFrame.Days)
    cerebro.addanalyzer(btanalyzers.DrawDown,    _name="drawdown")
    cerebro.addanalyzer(btanalyzers.Returns,     _name="returns")
    cerebro.addanalyzer(btanalyzers.TradeAnalyzer, _name="trades")

    # Load data feeds
    loaded = 0
    for ticker in tickers:
        df = fetch_historical(ticker, start, end)
        if df.empty:
            logger.warning("Skipping %s — no historical data.", ticker)
            continue

        # Backtrader needs tz-naive DatetimeIndex
        df_bt = df.copy()
        if df_bt.index.tz is not None:
            df_bt.index = df_bt.index.tz_localize(None)

        feed = PandasDataFeed(dataname=df_bt, name=ticker)
        cerebro.adddata(feed)
        loaded += 1

    if loaded == 0:
        logger.error("No data loaded — aborting backtest.")
        return {}

    # Add strategy
    cerebro.addstrategy(MomentumStrategy)

    # Run
    start_value = cerebro.broker.getvalue()
    results = cerebro.run()
    end_value = cerebro.broker.getvalue()

    strat = results[0]

    # Extract analyzer results
    sharpe_analysis   = strat.analyzers.sharpe.get_analysis()
    drawdown_analysis = strat.analyzers.drawdown.get_analysis()
    trade_analysis    = strat.analyzers.trades.get_analysis()

    total_return_pct = ((end_value - start_value) / start_value) * 100
    sharpe_ratio     = sharpe_analysis.get("sharperatio", float("nan")) or float("nan")
    max_drawdown_pct = drawdown_analysis.get("max", {}).get("drawdown", 0.0)
    num_trades       = len(strat.trade_log)
    win_rate         = _compute_win_rate(strat.trade_log)

    # Print tearsheet
    print("\n" + "=" * 50)
    print("  BACKTEST TEARSHEET")
    print("=" * 50)
    print(f"  Period          : {start} → {end}")
    print(f"  Tickers         : {', '.join(tickers[:loaded])}")
    print(f"  Initial Cash    : ${start_value:,.2f}")
    print(f"  Final Value     : ${end_value:,.2f}")
    print(f"  Total Return    : {total_return_pct:+.2f}%")
    print(f"  Sharpe Ratio    : {sharpe_ratio:.3f}")
    print(f"  Max Drawdown    : {max_drawdown_pct:.2f}%")
    print(f"  Win Rate        : {win_rate * 100:.1f}%")
    print(f"  Total Trades    : {num_trades}")
    print("=" * 50 + "\n")

    _save_trade_log(strat.trade_log, trade_log_path)

    # Plot equity curve
    if plot:
        try:
            cerebro.plot(style="candlestick", iplot=False)
        except Exception as exc:
            logger.warning("Interactive plot failed (%s). Saving to equity_curve.png", exc)
            try:
                import matplotlib
                matplotlib.use("Agg")
                import matplotlib.pyplot as plt
                figs = cerebro.plot(style="line", iplot=False)
                if figs:
                    figs[0][0].savefig("equity_curve.png", dpi=150)
                    logger.info("Equity curve saved to equity_curve.png")
            except Exception as plot_exc:
                logger.error("Could not save equity curve: %s", plot_exc)

    return {
        "total_return_pct": round(total_return_pct, 2),
        "sharpe_ratio":     round(sharpe_ratio, 3) if not pd.isna(sharpe_ratio) else None,
        "max_drawdown_pct": round(max_drawdown_pct, 2),
        "win_rate":         round(win_rate, 4),
        "num_trades":       num_trades,
        "final_value":      round(end_value, 2),
    }
