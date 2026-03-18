# Momentum Trading Bot

A production-grade, momentum-based automated stock trading bot built with Python 3.11+,
Alpaca Markets, Backtrader, yfinance, and APScheduler.

> **Disclaimer:** This bot is for educational and research purposes only.
> Backtested performance does not guarantee future results.
> Always paper trade extensively before risking real capital.
> The developer is solely responsible for all trading decisions and outcomes.

---

## Architecture

```
momentum_bot/
├── config.py       — Typed config loader (reads from .env)
├── data.py         — Data fetching (yfinance for history, Alpaca for live)
├── strategy.py     — Momentum signal logic (ROC + dual SMA + confirmation)
├── risk.py         — Position sizing, stop-loss, daily loss limit
├── broker.py       — Alpaca order execution wrapper with retry logic
├── backtest.py     — Backtrader setup, tearsheet, trade log CSV
├── scheduler.py    — APScheduler live trading loop (09:35 & 15:45 ET)
├── main.py         — CLI entry point
├── requirements.txt
├── .env.example
└── .gitignore
```

---

## Strategy Summary

| Indicator | Formula |
|-----------|---------|
| ROC | `(close_t - close_{t-n}) / close_{t-n}` |
| SMA Short | Rolling mean over `SMA_SHORT` days |
| SMA Long | Rolling mean over `SMA_LONG` days |

**BUY** when (confirmed on 2 consecutive bars):
- ROC > `MOMENTUM_THRESHOLD` (default 5%)
- Price > Long SMA
- Short SMA > Long SMA

**SELL** when (confirmed on 2 consecutive bars):
- ROC < 0, OR Short SMA crosses below Long SMA

---

## Risk Management

| Rule | Default |
|------|---------|
| Max risk per trade | 1% of portfolio |
| Stop-loss | 2% below entry |
| Take-profit | 6% above entry |
| Daily loss limit | 3% portfolio drawdown → halt + flatten |
| Max open positions | 5 |

Position sizing formula:
```
shares = floor( (portfolio_value × max_risk_per_trade) / (entry_price - stop_loss_price) )
```

---

## Setup

### 1. Clone the repository

```bash
git clone <your-repo-url>
cd stock_bot1.0
```

### 2. Create a virtual environment

```bash
python -m venv venv

# Linux / macOS
source venv/bin/activate

# Windows
venv\Scripts\activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment variables

```bash
cp .env.example .env
```

Open `.env` and fill in your Alpaca API credentials:

```env
ALPACA_API_KEY=your_api_key_here
ALPACA_SECRET_KEY=your_secret_key_here
ALPACA_BASE_URL=https://paper-api.alpaca.markets
```

Get your paper trading keys at: https://app.alpaca.markets/paper/dashboard/overview

> **Never commit your `.env` file.** It is listed in `.gitignore`.

---

## Running the Bot

### Backtest mode

Run a historical simulation over a date range:

```bash
python main.py --mode backtest --tickers AAPL MSFT NVDA --start 2022-01-01 --end 2024-01-01
```

With custom cash and no plot (headless / CI):

```bash
python main.py --mode backtest --tickers AAPL MSFT --start 2023-01-01 --end 2024-01-01 --cash 50000 --no-plot
```

**Outputs:**
- Tearsheet printed to console (Total Return, Sharpe, Max Drawdown, Win Rate)
- `trades.csv` — full trade log
- `equity_curve.png` — equity curve chart (if matplotlib display is available)

### Live paper trading

```bash
python main.py --mode live --paper
```

The scheduler starts and runs signal checks at:
- **09:35 AM ET** — Morning scan (open new positions)
- **03:45 PM ET** — Afternoon scan (manage / close positions)

Logs are written to `trading_bot.log` and `orders.log`.

### Live real-money trading

> **Warning:** This uses real funds. Paper trade first.

```bash
python main.py --mode live --live
```

You will be prompted to type `YES I UNDERSTAND` before trading begins.
You must also update `ALPACA_BASE_URL` in `.env` to the live endpoint:

```env
ALPACA_BASE_URL=https://api.alpaca.markets
```

---

## Configuration Reference

All parameters are set in `.env`. See `.env.example` for the full list.

| Variable | Default | Description |
|----------|---------|-------------|
| `ALPACA_API_KEY` | — | Alpaca API key (required) |
| `ALPACA_SECRET_KEY` | — | Alpaca secret key (required) |
| `ALPACA_BASE_URL` | paper endpoint | API base URL |
| `TICKERS` | AAPL,MSFT,NVDA,TSLA,GOOGL | Comma-separated universe |
| `LOOKBACK_DAYS` | 20 | ROC lookback window |
| `SMA_SHORT` | 10 | Short SMA window |
| `SMA_LONG` | 50 | Long SMA window |
| `MOMENTUM_THRESHOLD` | 0.05 | Min ROC for BUY signal |
| `MAX_RISK_PER_TRADE` | 0.01 | Max portfolio fraction risked per trade |
| `STOP_LOSS_PCT` | 0.02 | Stop-loss % below entry |
| `TAKE_PROFIT_PCT` | 0.06 | Take-profit % above entry |
| `MAX_DAILY_LOSS_PCT` | 0.03 | Daily loss limit before halting |
| `MAX_POSITIONS` | 5 | Maximum concurrent open positions |
| `BACKTEST_START` | 2022-01-01 | Default backtest start |
| `BACKTEST_END` | 2024-01-01 | Default backtest end |
| `INITIAL_CASH` | 100000 | Starting capital for backtest |
| `LOG_LEVEL` | INFO | Python log level |
| `LOG_FILE` | trading_bot.log | Application log file path |

---

## Deployment

### AWS EC2 / Raspberry Pi

1. Transfer files to the server
2. Install dependencies as above
3. Set up `.env` on the server
4. Run with `nohup` or as a `systemd` service:

```bash
nohup python main.py --mode live --paper > /dev/null 2>&1 &
```

**systemd service example** (`/etc/systemd/system/momentum_bot.service`):

```ini
[Unit]
Description=Momentum Trading Bot
After=network.target

[Service]
User=ubuntu
WorkingDirectory=/home/ubuntu/stock_bot1.0
ExecStart=/home/ubuntu/stock_bot1.0/venv/bin/python main.py --mode live --paper
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable momentum_bot
sudo systemctl start momentum_bot
sudo systemctl status momentum_bot
```

### Heroku

Add a `Procfile`:

```
worker: python main.py --mode live --paper
```

Set env vars via Heroku CLI:

```bash
heroku config:set ALPACA_API_KEY=your_key ALPACA_SECRET_KEY=your_secret
```

---

## Log Files

| File | Contents |
|------|----------|
| `trading_bot.log` | Main application log (all modules) |
| `orders.log` | Dedicated order submission / fill log |
| `trades.csv` | Backtest trade log |
| `equity_curve.png` | Backtest equity curve chart |

---

## License

MIT License. Use at your own risk.
