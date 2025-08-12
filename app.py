import os
import logging
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

import requests
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler,
    ContextTypes, ConversationHandler, filters
)

# ---------- Logging ----------
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ---------- Env ----------
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
COINLAYER_KEY = os.getenv("COINLAYER_KEY", "").strip()

if not BOT_TOKEN:
    raise SystemExit("Missing BOT_TOKEN environment variable")

# ---------- Conversation states ----------
CHOOSING, TYPING_AMOUNT = range(2)

PAIRS = [
    "RUB→USD", "RUB→EUR", "RUB→USDT",
    "UAH→RUB", "UAH→USD", "UAH→EUR", "UAH→USDT",
]

KEYBOARD = ReplyKeyboardMarkup(
    [["RUB→USD", "RUB→EUR", "RUB→USDT"],
     ["UAH→RUB", "UAH→USD", "UAH→EUR"],
     ["UAH→USDT"]],
    resize_keyboard=True
)

# ---------- Helpers ----------
def _to_decimal(num_text: str) -> Decimal:
    s = num_text.strip().replace(" ", "").replace(",", ".")
    return Decimal(s)

def _q2(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

def _q4(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

def _safe_get(d: dict, *keys, default=None):
    cur = d
    for k in keys:
        if not isinstance(cur, dict) or k not in cur:
            return default
        cur = cur[k]
    return cur

# --- Primary fiat source: exchangerate.host ---
def _fiat_convert_exchangerate_host(base: str, target: str, amount: Decimal) -> tuple[Decimal, Decimal]:
    url = "https://api.exchangerate.host/convert"
    params = {"from": base, "to": target, "amount": str(amount)}
    r = requests.get(url, params=params, timeout=15)
    r.raise_for_status()
    j = r.json()
    # expected keys: success(bool), result(number), info:{rate:number}
    result = j.get("result", None)
    rate = _safe_get(j, "info", "rate")
    if result is None or rate is None:
        raise ValueError(f"exchangerate.host response without result/rate: {j}")
    return Decimal(str(result)), Decimal(str(rate))

# --- Fallback fiat source: open.er-api.com ---
def _fiat_convert_erapi(base: str, target: str, amount: Decimal) -> tuple[Decimal, Decimal]:
    url = f"https://open.er-api.com/v6/latest/{base}"
    r = requests.get(url, timeout=15)
    r.raise_for_status()
    j = r.json()
    if j.get("result") != "success":
        raise ValueError(f"er-api error: {j}")
    rate = j["rates"].get(target)
    if rate is None:
        raise ValueError(f"Rate {base}->{target} not found in er-api response")
    rate_dec = Decimal(str(rate))
    return _q2(amount * rate_dec), rate_dec

def get_fiat_conversion(base: str, target: str, amount: Decimal) -> tuple[Decimal, Decimal, str]:
    """Convert fiat->fiat with robust fallback. Returns (result, unit_rate, source_name)."""
    try:
        res, rate = _fiat_convert_exchangerate_host(base, target, amount)
        return Decimal(str(res)), Decimal(str(rate)), "exchangerate.host"
    except Exception as e1:
        logger.warning("Primary fiat source failed: %s", e1)
        # fallback
        res, rate = _fiat_convert_erapi(base, target, amount)
        return Decimal(str(res)), Decimal(str(rate)), "open.er-api.com"

# --- USDT via Coinlayer ---
def get_usdt_price_in_fiat(target_fiat: str) -> Decimal:
    if not COINLAYER_KEY:
        raise ValueError("COINLAYER_KEY is missing")
    url = "https://api.coinlayer.com/live"
    params = {"access_key": COINLAYER_KEY, "symbols": "USDT", "target": target_fiat.upper()}
    r = requests.get(url, params=params, timeout=15)
    r.raise_for_status()
    j = r.json()
    if not j.get("success"):
        raise ValueError(f"Coinlayer error: {j.get('error', j)}")
    rate = _safe_get(j, "rates", "USDT")
    if rate is None:
        raise ValueError("USDT rate missing in Coinlayer response")
    return Decimal(str(rate))

def convert_amount(base: str, target: str, amount: Decimal) -> tuple[Decimal, str]:
    base = base.upper().strip()
    target = target.upper().strip()

    if target == "USDT":
        price = get_usdt_price_in_fiat(base)  # price of 1 USDT in base
        if price <= 0:
            raise ValueError("Invalid USDT price")
        result = _q2(amount / price)
        details = f"Курс 1 USDT = {_q4(price)} {base} (источник: Coinlayer)"
        return result, details
    else:
        res, unit_rate, src = get_fiat_conversion(base, target, amount)
        details = f"Курс 1 {base} = {_q4(unit_rate)} {target} (источник: {src})"
        # res из первого источника может быть не округлён — округлим красиво до 0.01
        return _q2(Decimal(str(res))), details

# ---------- Handlers ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Я конвертирую валюты. Выберите пару и затем отправьте сумму.",
        reply_markup=KEYBOARD
    )
    return CHOOSING

async def choose_pair(update: Update, context: ContextTypes.DEFAULT_TYPE):
    choice = (update.message.text or "").strip()
    if choice not in PAIRS:
        await update.message.reply_text("Пожалуйста, выберите пару с клавиатуры.", reply_markup=KEYBOARD)
        return CHOOSING
    context.user_data["pair"] = choice
    await update.message.reply_text(f"Введите сумму в {choice.split('→')[0]}:", reply_markup=ReplyKeyboardRemove())
    return TYPING_AMOUNT

async def amount_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pair = context.user_data.get("pair")
    if not pair:
        await update.message.reply_text("Сначала выберите пару.", reply_markup=KEYBOARD)
        return CHOOSING
    base, target = pair.split("→")

    text = (update.message.text or "").strip()
    try:
        amount = _to_decimal(text)
        if amount <= 0:
            raise InvalidOperation
    except Exception:
        await update.message.reply_text("Введите положительное число. Пример: 1000 или 1000,50")
        return TYPING_AMOUNT

    try:
        result, details = convert_amount(base, target, amount)
        await update.message.reply_text(
            f"{_q2(amount)} {base} = {_q2(result)} {target}\n{details}",
            reply_markup=KEYBOARD
        )
    except Exception as e:
        logger.exception("Conversion error")
        await update.message.reply_text(
            "Курс временно недоступен. Попробуйте позже или другую пару.",
            reply_markup=KEYBOARD
        )
    return CHOOSING

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Ок, до связи!", reply_markup=ReplyKeyboardRemove())
    return ConversationHandler.END

def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            CHOOSING: [MessageHandler(filters.TEXT & ~filters.COMMAND, choose_pair)],
            TYPING_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, amount_input)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True
    )
    app.add_handler(conv)
    app.add_handler(CommandHandler("cancel", cancel))

    logger.info("Bot started")
    app.run_polling(close_loop=False)

if __name__ == "__main__":
    main()
