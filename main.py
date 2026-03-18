"""
main.py
-------
CLI entry point for the momentum trading bot.

Usage:
    python main.py --mode backtest --tickers AAPL MSFT NVDA --start 2022-01-01 --end 2024-01-01
    python main.py --mode live --paper
    python main.py --mode live --live   # requires explicit flag for real money

Defaults:
    - mode:    required (backtest | live)
    - tickers: from TICKERS env var (config.py)
    - start:   from BACKTEST_START env var (default 2022-01-01)
    - end:     from BACKTEST_END env var (default 2024-01-01)
    - trading: --paper (default) | --live (explicit real-money flag)

IMPORTANT:
    Paper trading is always the default. Real-money trading requires the
    explicit --live flag AND the ALPACA_BASE_URL to be set to the live
    endpoint. Never hardcode API keys.
"""

import argparse
import logging
import os
import sys

# ---------------------------------------------------------------------------
# Bootstrap logging before importing anything else
# ---------------------------------------------------------------------------

def _setup_logging(log_level: str = "INFO", log_file: str = "trading_bot.log") -> None:
    """
    Configure root logging to both stdout and a rotating file.

    Args:
        log_level (str): Logging level name ("DEBUG", "INFO", "WARNING", etc.).
        log_file (str): Path for the log file.

    Side effects:
        Configures the root logger with two handlers.
    """
    fmt = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"

    logging.basicConfig(
        level=getattr(logging, log_level, logging.INFO),
        format=fmt,
        datefmt=datefmt,
        handlers=[
            logging.StreamHandler(sys.stdout),
            logging.FileHandler(log_file, encoding="utf-8"),
        ],
    )


# Import config (triggers .env load) — after logging is set up
try:
    import config
    _setup_logging(log_level=config.LOG_LEVEL, log_file=config.LOG_FILE)
except EnvironmentError as e:
    # config.py raises EnvironmentError for missing required vars
    logging.basicConfig(level=logging.ERROR)
    logging.error("Configuration error: %s", e)
    sys.exit(1)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------

def parse_args(argv=None) -> argparse.Namespace:
    """
    Parse and validate CLI arguments.

    Args:
        argv (list | None): Argument list (defaults to sys.argv[1:]).

    Returns:
        argparse.Namespace: Parsed arguments.

    Raises:
        SystemExit: On invalid arguments (handled by argparse).
    """
    parser = argparse.ArgumentParser(
        prog="momentum_bot",
        description="Momentum-based algorithmic trading bot (Alpaca + Backtrader)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py --mode backtest --tickers AAPL MSFT NVDA --start 2022-01-01 --end 2024-01-01
  python main.py --mode live --paper
  python main.py --mode live --live
        """,
    )

    parser.add_argument(
        "--mode",
        choices=["backtest", "live"],
        required=True,
        help="Run mode: 'backtest' for historical simulation, 'live' for Alpaca trading.",
    )

    # Backtest-specific args
    parser.add_argument(
        "--tickers",
        nargs="+",
        default=None,
        metavar="TICKER",
        help="Space-separated list of tickers (e.g. AAPL MSFT NVDA). "
             "Defaults to TICKERS env var.",
    )
    parser.add_argument(
        "--start",
        default=None,
        metavar="YYYY-MM-DD",
        help="Backtest start date. Defaults to BACKTEST_START env var.",
    )
    parser.add_argument(
        "--end",
        default=None,
        metavar="YYYY-MM-DD",
        help="Backtest end date. Defaults to BACKTEST_END env var.",
    )
    parser.add_argument(
        "--cash",
        type=float,
        default=None,
        metavar="AMOUNT",
        help="Initial cash for backtest. Defaults to INITIAL_CASH env var.",
    )
    parser.add_argument(
        "--no-plot",
        action="store_true",
        help="Disable equity curve plot (useful in headless / CI environments).",
    )

    # Live mode flags — mutually exclusive, paper is default
    live_group = parser.add_mutually_exclusive_group()
    live_group.add_argument(
        "--paper",
        action="store_true",
        default=True,
        help="Use Alpaca paper trading (default).",
    )
    live_group.add_argument(
        "--live",
        action="store_true",
        default=False,
        help="[REAL MONEY] Use Alpaca live trading. Requires explicit confirmation.",
    )

    return parser.parse_args(argv)


# ---------------------------------------------------------------------------
# Mode runners
# ---------------------------------------------------------------------------

def run_backtest_mode(args: argparse.Namespace) -> None:
    """
    Execute the backtesting pipeline.

    Args:
        args (argparse.Namespace): Parsed CLI arguments.

    Side effects:
        Downloads historical data, runs Backtrader, saves trades.csv,
        optionally saves equity_curve.png.
    """
    from backtest import run_backtest

    tickers = args.tickers or config.TICKERS
    start   = args.start   or config.BACKTEST_START
    end     = args.end     or config.BACKTEST_END
    cash    = args.cash    or config.INITIAL_CASH
    plot    = not args.no_plot

    logger.info("MODE: BACKTEST | tickers=%s | %s → %s | cash=$%.0f",
                tickers, start, end, cash)

    results = run_backtest(
        tickers=tickers,
        start=start,
        end=end,
        initial_cash=cash,
        plot=plot,
    )

    if results:
        logger.info("Backtest complete. Results: %s", results)
    else:
        logger.error("Backtest returned no results.")
        sys.exit(1)


def run_live_mode(args: argparse.Namespace) -> None:
    """
    Start the live trading scheduler.

    If --live is specified (real money), prompts for explicit user
    confirmation before proceeding.

    Args:
        args (argparse.Namespace): Parsed CLI arguments.

    Side effects:
        Starts the APScheduler; blocks until interrupted.
    """
    from scheduler import run_scheduler

    if args.live:
        # Safety gate for real-money trading
        logger.warning("=" * 60)
        logger.warning("  *** REAL-MONEY TRADING MODE REQUESTED ***")
        logger.warning("  This will trade with REAL funds via Alpaca.")
        logger.warning("  Make sure ALPACA_BASE_URL points to the live endpoint.")
        logger.warning("=" * 60)

        confirm = input("\nType 'YES I UNDERSTAND' to proceed with real-money trading: ").strip()
        if confirm != "YES I UNDERSTAND":
            logger.info("Real-money trading not confirmed. Exiting.")
            sys.exit(0)

        # Validate that the URL is a live endpoint
        if "paper-api" in config.ALPACA_BASE_URL:
            logger.error(
                "ALPACA_BASE_URL still points to paper API (%s) "
                "but --live was specified. Update your .env file.",
                config.ALPACA_BASE_URL,
            )
            sys.exit(1)

        logger.info("Real-money trading CONFIRMED. Starting scheduler...")
    else:
        # Default: paper trading
        if "paper-api" not in config.ALPACA_BASE_URL:
            logger.warning(
                "ALPACA_BASE_URL (%s) does not look like a paper endpoint. "
                "Did you mean to use --live?",
                config.ALPACA_BASE_URL,
            )
        logger.info("MODE: LIVE (PAPER TRADING) | URL=%s", config.ALPACA_BASE_URL)

    run_scheduler()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    """
    Main entry point. Parses CLI args and dispatches to the correct mode.

    Side effects:
        Runs the bot until completion or interruption.
    """
    args = parse_args()
    config.log_config_summary()

    if args.mode == "backtest":
        run_backtest_mode(args)
    elif args.mode == "live":
        run_live_mode(args)
    else:
        logger.error("Unknown mode: %s", args.mode)
        sys.exit(1)


if __name__ == "__main__":
    main()
