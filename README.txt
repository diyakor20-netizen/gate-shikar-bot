# Gate Shikar Telegram Bot

## What it does
- Scans Gate.io public spot USDT markets.
- Checks 15-minute candles for EMA trend/crossover, relative volume expansion and RSI.
- Sends a proposed entry, ATR-based stop and two targets to Telegram.
- Does not place orders and does not need Gate API keys.

## Important limitations
This is a starter heuristic, not a proven profitable strategy. It can miss moves and generate false signals. Prices are based on the last closed/recent candle, and execution slippage/fees are not included. Test with paper trading before risking money. A signal is not a guarantee.

## Deploy
1. Create a Python service on a hosting provider that supports always-on background workers.
2. Upload these files or connect the repository.
3. Set the environment variable `TELEGRAM_BOT_TOKEN` to the token from BotFather in the host's secret/environment-variable settings. Do not paste it into source code or public chats.
4. Start command: `python bot.py`
5. Open your Telegram bot and send `/start`.
6. Use `/status` to check it, `/stop` to stop alerts.

Optional environment variables:
- `SCAN_SECONDS` (default 180)
- `TOP_MARKETS` (default 35)
- `MIN_QUOTE_VOLUME` (default 1000000)
- `RISK_USD` (default 5)
- `CAPITAL_USD` (default 500)

## Security
- Never share your Telegram token.
- Rotate it with BotFather if it is exposed.
- No Gate account credentials or API keys are used.
