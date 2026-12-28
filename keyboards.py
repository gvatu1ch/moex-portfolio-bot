"""Клавиатуры главного меню и шагов диалога."""

from __future__ import annotations

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)


BTN_FIND = "Найти инструмент"
BTN_YIELD = "Рассчитать доходность"
BTN_PORTFOLIO = "Портфель"
BTN_ADD = "Добавить сделку"
BTN_EXPORT = "Экспорт отчёта"
BTN_EXCEL = "Подробнее в Excel"
BTN_DEPOSIT = "Пополнить"
BTN_WITHDRAW = "Вывести"
BTN_HELP = "Помощь"
BTN_CANCEL = "Отмена"

MENU_BUTTONS = {
    BTN_FIND,
    BTN_YIELD,
    BTN_PORTFOLIO,
    BTN_ADD,
    BTN_EXPORT,
    BTN_EXCEL,
    BTN_DEPOSIT,
    BTN_WITHDRAW,
    BTN_HELP,
    BTN_CANCEL,
}


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_FIND), KeyboardButton(text=BTN_YIELD)],
            [KeyboardButton(text=BTN_PORTFOLIO), KeyboardButton(text=BTN_ADD)],
            [KeyboardButton(text=BTN_EXPORT), KeyboardButton(text=BTN_EXCEL)],
            [KeyboardButton(text=BTN_DEPOSIT), KeyboardButton(text=BTN_WITHDRAW)],
            [KeyboardButton(text=BTN_HELP)],
        ],
        resize_keyboard=True,
        input_field_placeholder="Выберите действие или введите тикер",
    )


def cancel_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=BTN_CANCEL)]],
        resize_keyboard=True,
    )


def tax_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Учесть НДФЛ 13%", callback_data="tax:yes"),
                InlineKeyboardButton(text="Без налога", callback_data="tax:no"),
            ]
        ]
    )


def side_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Покупка", callback_data="side:buy"),
                InlineKeyboardButton(text="Продажа", callback_data="side:sell"),
            ]
        ]
    )


def today_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Сегодня", callback_data="date:today")]
        ]
    )


def confirm_percent_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Да, это проценты", callback_data="price:pct"),
                InlineKeyboardButton(text="Нет, это рубли", callback_data="price:rub"),
            ]
        ]
    )


def search_keyboard(rows: list[dict]) -> InlineKeyboardMarkup:
    buttons = []
    for row in rows[:8]:
        secid = str(row.get("secid"))
        title = f"{secid} · {row.get('shortname') or ''}".strip()
        buttons.append([InlineKeyboardButton(text=title[:64], callback_data=f"pick:{secid}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)
