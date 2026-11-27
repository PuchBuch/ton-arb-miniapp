from aiogram import Bot, Dispatcher, types
from aiogram.filters import CommandStart
from aiogram.types import WebAppInfo, InlineKeyboardMarkup, InlineKeyboardButton
from app.config import settings

bot = Bot(token=settings.BOT_TOKEN)
dp = Dispatcher()

@dp.message(CommandStart())
async def cmd_start(message: types.Message):
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="📊 Открыть арбитраж и алерты TON",
            web_app=WebAppInfo(url=settings.WEBAPP_URL)
        )
    ]])
    await message.answer(
        "Добро пожаловать! Отслеживайте спреды между биржами и TON DEX (STON.fi / DeDust), "
        "подключайте TON Space через TON Connect и настраивайте уведомления о скачках курса.",
        reply_markup=kb
    )
