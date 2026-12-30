# TradeKing Cloud Trading Automation

EngineAutomation / NSE Trade King signal engine (signals only, no order placement)
running headless in the cloud Mon-Fri 09:00-15:20 IST on NSE market days,
with Angel One SmartAPI live data and Telegram signal alerts.

- `tk/` - signal engine (strategy, live scanning, backtest, swing, global cues)
- `TradeKing.py` - desktop/server launcher
- `supervisor.py` + `RELIABILITY.md` - watchdog that restarts the engine
  after a cloud VM restart and alerts on Telegram (wrapper only, no strategy)
- `cloud_runner.py` - headless cloud runner: NSE holiday calendar, Telegram
  alerts for fresh signals (all grades, labelled), T1/T2/SL/square-off updates,
  start and end-of-day summary messages

Credentials are read from environment variables / a private `.env.private`
file (git-ignored, never commit): TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID,
ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_MPIN, ANGEL_TOTP_SECRET.
