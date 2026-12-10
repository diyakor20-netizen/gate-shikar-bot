import os, time, logging, asyncio
from datetime import datetime, timezone
import aiohttp
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
GATE = "https://api.gateio.ws/api/v4"
SCAN_SECONDS = int(os.getenv("SCAN_SECONDS", "180"))
TOP_MARKETS = int(os.getenv("TOP_MARKETS", "35"))
MIN_QUOTE_VOLUME = float(os.getenv("MIN_QUOTE_VOLUME", "1000000"))
RISK_USD = float(os.getenv("RISK_USD", "5"))
CAPITAL_USD = float(os.getenv("CAPITAL_USD", "500"))

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("gate-shikar")
subscribers = set()
sent_signals = {}

async def get_json(session, path, params=None):
    async with session.get(GATE + path, params=params, timeout=20) as r:
        r.raise_for_status()
        return await r.json()

def ema(values, period):
    k = 2 / (period + 1)
    out = [values[0]]
    for x in values[1:]:
        out.append(x * k + out[-1] * (1-k))
    return out

def rsi(values, period=14):
    if len(values) <= period:
        return 50
    gains, losses = [], []
    for i in range(1, len(values)):
        d = values[i] - values[i-1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    ag = sum(gains[-period:]) / period
    al = sum(losses[-period:]) / period
    if al == 0:
        return 100
    return 100 - 100/(1 + ag/al)

async def analyze_pair(session, pair):
    rows = await get_json(session, "/spot/candlesticks",
                          {"currency_pair": pair, "interval": "15m", "limit": 80})
    # Gate candle format: [timestamp, volume, close, high, low, open]
    rows = list(reversed(rows))
    closes = [float(x[2]) for x in rows]
    highs = [float(x[3]) for x in rows]
    lows = [float(x[4]) for x in rows]
    vols = [float(x[1]) for x in rows]
    if len(closes) < 50:
        return None
    e9, e21 = ema(closes, 9), ema(closes, 21)
    last = closes[-1]
    # Require trend alignment, fresh EMA reclaim/crossover, volume expansion,
    # and avoid already overextended RSI readings.
    crossed = e9[-2] <= e21[-2] and e9[-1] > e21[-1]
    aligned = e9[-1] > e21[-1] and last > e9[-1]
    avg_vol = sum(vols[-21:-1]) / 20
    vol_ratio = vols[-1] / avg_vol if avg_vol else 0
    strength = rsi(closes)
    if not ((crossed or aligned) and vol_ratio >= 1.6 and 52 <= strength <= 69):
        return None

    # ATR(14) from true ranges
    trs = []
    for i in range(1, len(closes)):
        trs.append(max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1])))
    atr = sum(trs[-14:]) / 14
    entry = last
    stop = entry - 1.5 * atr
    risk_pct = (entry-stop)/entry
    if risk_pct <= 0 or risk_pct > 0.045:
        return None
    tp1 = entry + 1.5*(entry-stop)
    tp2 = entry + 2.5*(entry-stop)
    position = min(CAPITAL_USD, RISK_USD/risk_pct)
    return {
        "pair": pair, "entry": entry, "stop": stop, "tp1": tp1, "tp2": tp2,
        "position": position, "risk": RISK_USD,
        "vol_ratio": vol_ratio, "rsi": strength,
        "rr1": 1.5, "rr2": 2.5
    }

def fmt(x):
    if x >= 100: return f"{x:.3f}"
    if x >= 1: return f"{x:.5f}"
    if x >= 0.01: return f"{x:.6f}"
    return f"{x:.8f}"

def signal_text(s):
    qty = s["position"] / s["entry"]
    return (
        f"🎯 فرصت احتمالی اسپات: {s['pair']}\n\n"
        f"ورود پیشنهادی: {fmt(s['entry'])} USDT\n"
        f"حد ضرر: {fmt(s['stop'])}\n"
        f"هدف اول: {fmt(s['tp1'])}\n"
        f"هدف دوم: {fmt(s['tp2'])}\n\n"
        f"مبلغ پوزیشن: حدود ${s['position']:.2f}\n"
        f"مقدار تقریبی ارز: {qty:.6g}\n"
        f"ریسک تا حد ضرر: حدود ${s['risk']:.2f} (قبل از کارمزد و لغزش)\n"
        f"نسبت سود به زیان: 1:1.5 و 1:2.5\n\n"
        f"حجم کندل نسبت به میانگین: {s['vol_ratio']:.1f} برابر\n"
        f"RSI پانزده‌دقیقه: {s['rsi']:.1f}\n"
        f"⏱ زمان بررسی: {datetime.now(timezone.utc).strftime('%H:%M UTC')}\n\n"
        "هشدار: سیگنال الگوریتمی است، تضمین سود نیست. قبل از سفارش، قیمت لحظه‌ای و نقدشوندگی را کنترل کن."
    )

async def scan_loop(app):
    await asyncio.sleep(10)
    while True:
        try:
            async with aiohttp.ClientSession() as session:
                tickers = await get_json(session, "/spot/tickers")
                markets = []
                for t in tickers:
                    pair = t.get("currency_pair", "")
                    qv = float(t.get("quote_volume", 0) or 0)
                    if pair.endswith("_USDT") and qv >= MIN_QUOTE_VOLUME:
                        markets.append((qv, pair))
                markets.sort(reverse=True)
                candidates = [p for _, p in markets[:TOP_MARKETS]]
                sem = asyncio.Semaphore(6)

                async def limited(pair):
                    async with sem:
                        try:
                            return await analyze_pair(session, pair)
                        except Exception as e:
                            log.warning("scan %s: %s", pair, e)
                            return None

                results = await asyncio.gather(*(limited(p) for p in candidates))
                signals = [s for s in results if s]
                signals.sort(key=lambda x: (x["vol_ratio"], x["rr2"]), reverse=True)
                for s in signals[:3]:
                    key = s["pair"]
                    # Avoid repeating the same pair within 6 hours
                    if time.time() - sent_signals.get(key, 0) < 21600:
                        continue
                    msg = signal_text(s)
                    for chat_id in list(subscribers):
                        try:
                            await app.bot.send_message(chat_id=chat_id, text=msg)
                        except Exception as e:
                            log.warning("send to %s failed: %s", chat_id, e)
                    sent_signals[key] = time.time()
        except Exception as e:
            log.exception("scan loop error: %s", e)
        await asyncio.sleep(SCAN_SECONDS)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.effective_chat.id
    subscribers.add(chat_id)
    await update.message.reply_text(
        "✅ شکارچی فرصت‌های Gate فعال شد.\n"
        "بازار اسپات USDT را هر چند دقیقه بررسی می‌کنم و فقط در صورت تشکیل شرایط الگوریتمی پیام می‌فرستم.\n\n"
        "/status وضعیت ربات\n"
        "/stop توقف پیام‌ها\n"
        "/start فعال‌سازی دوباره\n\n"
        "این نسخه سفارش ثبت نمی‌کند و سود را تضمین نمی‌کند."
    )

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = "فعال" if update.effective_chat.id in subscribers else "غیرفعال"
    await update.message.reply_text(
        f"وضعیت دریافت پیام: {state}\n"
        f"فاصله بررسی: {SCAN_SECONDS} ثانیه\n"
        f"بازار: Gate Spot / USDT\n"
        f"حداکثر بازارهای بررسی‌شده در هر دور: {TOP_MARKETS}"
    )

async def stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    subscribers.discard(update.effective_chat.id)
    await update.message.reply_text("پیام‌های سیگنال برای این چت متوقف شد. برای فعال‌سازی دوباره /start را بزن.")

async def post_init(app):
    app.create_task(scan_loop(app))

def main():
    if not TOKEN:
        raise RuntimeError("Set TELEGRAM_BOT_TOKEN in your hosting environment variables.")
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("status", status))
    app.add_handler(CommandHandler("stop", stop))
    app.run_polling()

if __name__ == "__main__":
    main()
