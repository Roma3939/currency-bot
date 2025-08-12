import os
import logging
from decimal import Decimal, ROUND_HALF_UP

import requests
from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler,
    ContextTypes, ConversationHandler, filters
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN")
COINLAYER_KEY = os.getenv("COINLAYER_KEY")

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

def get_fiat_conversion(base, target, amount):
    url = "https://api.exchangerate.host/convert"
    resp = requests.get(url, params={"from": base, "to": target, "amount": str(amount)}, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    return Decimal(str(data["result"]))

def get_usdt_price_in_fiat(target_fiat):
    url = "https://api.coinlayer.com/live"
    params = {
        "access_key": COINLAYER_KEY,
        "symbols": "USDT",
        "target": target_fiat
    }
    resp = requests.get(url, params=params, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    if not data.get("success"):
        raise ValueError(data.get("error", "Unknown error"))
    return Decimal(str(data["rates"]["USDT"]))

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Я конвертирую валюты. Выберите пару:", reply_markup=KEYBOARD
    )
    return CHOOSING

async def choose_pair(update: Update, context: ContextTypes.DEFAULT_TYPE):
    choice = update.message.text.strip()
    if choice not in PAIRS:
        await update.message.reply_text("Выберите пару с клавиатуры.", reply_markup=KEYBOARD)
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
    try:
        amount = Decimal(update.message.text.strip().replace(",", "."))
    except:
        await update.message.reply_text("Введите корректное число.")
        return TYPING_AMOUNT
    try:
        if target == "USDT":
            price = get_usdt_price_in_fiat(base)
            result = (amount / price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            details = f"Курс 1 USDT = {price} {base}"
        else:
            result = get_fiat_conversion(base, target, amount)
            unit_rate = get_fiat_conversion(base, target, Decimal(1))
            details = f"Курс 1 {base} = {unit_rate.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)} {target}"
        await update.message.reply_text(
            f"{amount} {base} = {result} {target}\n{details}",
            reply_markup=KEYBOARD
        )
    except Exception as e:
        await update.message.reply_text(f"Ошибка: {e}", reply_markup=KEYBOARD)
    return CHOOSING

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Пока!", reply_markup=ReplyKeyboardRemove())
    return ConversationHandler.END

def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            CHOOSING: [MessageHandler(filters.TEXT & ~filters.COMMAND, choose_pair)],
            TYPING_AMOUNT: [MessageHandler(filters.TEXT & ~filters.COMMAND, amount_input)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    app.add_handler(conv_handler)
    app.run_polling()

if __name__ == "__main__":
    main()
