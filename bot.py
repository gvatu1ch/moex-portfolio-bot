"""Telegram-бот учёта портфеля российских акций и облигаций.

Запуск:
    python bot.py

Перед стартом скопируйте .env.example в .env и укажите BOT_TOKEN.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Message

from calculations import (
    annual_coupon_rub,
    bond_price_to_rubles,
    calculate_bond_deal,
    commission_in_rubles,
    parse_date,
)
from config import BOT_TOKEN, PORT, TAX_RATE, WEBHOOK_BASE, WEBHOOK_PATH, WEBHOOK_SECRET
from db import Database
from formatters import (
    NOT_FOUND_TEXT,
    bond_yield_card,
    excel_help_text,
    instrument_card,
    md,
    portfolio_card,
    search_choices_text,
)
from keyboards import (
    BTN_ADD,
    BTN_CANCEL,
    BTN_DEPOSIT,
    BTN_EXCEL,
    BTN_EXPORT,
    BTN_FIND,
    BTN_HELP,
    BTN_PORTFOLIO,
    BTN_WITHDRAW,
    BTN_YIELD,
    MENU_BUTTONS,
    cancel_menu,
    confirm_percent_keyboard,
    main_menu,
    search_keyboard,
    side_keyboard,
    tax_keyboard,
    today_keyboard,
)
from moex_api import Instrument, InstrumentNotFound, MoexApiError, MoexClient
from portfolio import build_report, cashflows_for_excel, report_to_csv
from states import AddSG, CashSG, FindSG, YieldSG

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("moex-bot")

router = Router()
db = Database()
moex = MoexClient()

START_TEXT = (
    "*Бот учёта портфеля Мосбиржи*\n\n"
    "Помогаю найти акцию, облигацию или фонд, посчитать доходность облигации "
    "и вести журнал сделок.\n\n"
    "*Команды*\n"
    "/start — это описание\n"
    "/find — найти инструмент по тикеру или ISIN\n"
    "/add — добавить сделку\n"
    "/portfolio — сводка портфеля\n"
    "/export — текстовый отчёт для Excel\n"
    "/help — краткая справка\n"
    "/cancel — прервать текущий ввод\n\n"
    "Кнопки меню дублируют основные действия. "
    "Котировки берутся с ISS Мосбиржи, данные хранятся локально в SQLite."
)

HELP_TEXT = (
    "*Как пользоваться*\n\n"
    "1. «Найти инструмент» — карточка бумаги: цена, купон, НКД, YTM или дивиденды.\n"
    "2. «Рассчитать доходность» — текущая доходность и упрощённая YTM облигации.\n"
    "3. «Добавить сделку» — покупка или продажа в журнал.\n"
    "4. «Портфель» — позиции, прибыль и упрощённый XIRR.\n"
    "5. «Пополнить» / «Вывести» — внешние денежные потоки для доходности.\n\n"
    "Для облигаций цену можно ввести в рублях или в процентах от номинала, "
    "например `165,37` или `23,5%`.\n"
    "Дата сделки — `YYYY-MM-DD` либо кнопка «Сегодня».\n"
    "Точный YTM и XIRR можно повторить в Excel: кнопка «Подробнее в Excel»."
)


def parse_number(text: str) -> float:
    cleaned = text.strip().replace(" ", "").replace(",", ".")
    cleaned = cleaned.replace("%", "").replace("руб.", "").replace("руб", "")
    return float(cleaned)


def parse_commission(text: str) -> tuple[float, str]:
    raw = text.strip().lower().replace(" ", "").replace(",", ".")
    if raw in {"0", "нет", "-", "no"}:
        return 0.0, "rub"
    if raw.endswith("%"):
        return float(raw[:-1]), "percent"
    raw = raw.replace("руб.", "").replace("руб", "")
    return float(raw), "rub"


def looks_like_percent_quote(value: float, instrument: Instrument) -> bool:
    """Эвристика: облигации на MOEX почти всегда котируются около 20–150% номинала."""
    if instrument.sec_type != "bond" or not instrument.face_value:
        return False
    return 0 < value <= 200 and value < instrument.face_value * 0.5


async def remember_user(message: Message) -> None:
    user = message.from_user
    if user:
        await db.ensure_user(user.id, user.username, user.first_name)


async def load_instrument(query: str) -> Instrument:
    item = await moex.get_instrument(query)
    await db.upsert_security(item.as_security_row())
    return item


async def send_main(message: Message, text: str, **kwargs: Any) -> None:
    await message.answer(text, reply_markup=main_menu(), **kwargs)


async def build_user_report(user_id: int):
    transactions = await db.list_transactions(user_id)
    tickers = sorted({tx["ticker"] for tx in transactions if tx.get("ticker") and tx["tx_type"] in {"buy", "sell"}})
    quotes = await moex.get_quotes(tickers) if tickers else {}
    for item in quotes.values():
        await db.upsert_security(item.as_security_row())
    return transactions, build_report(transactions, quotes)


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    await state.clear()
    await remember_user(message)
    await send_main(message, START_TEXT)


@router.message(Command("help"))
@router.message(F.text == BTN_HELP)
async def cmd_help(message: Message, state: FSMContext) -> None:
    await state.clear()
    await send_main(message, HELP_TEXT)


@router.message(Command("cancel"))
@router.message(F.text == BTN_CANCEL)
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await send_main(message, "Ввод отменён. Выберите действие в меню.")


@router.message(Command("find"))
@router.message(F.text == BTN_FIND)
async def cmd_find(message: Message, state: FSMContext) -> None:
    await remember_user(message)
    await state.set_state(FindSG.query)
    await message.answer(
        "Введите тикер или ISIN.\nПримеры: `VTBR`, `SBER`, `RU000A1086N2`.",
        reply_markup=cancel_menu(),
    )


@router.message(FindSG.query, F.text, ~F.text.in_(MENU_BUTTONS))
async def find_query(message: Message, state: FSMContext) -> None:
    query = (message.text or "").strip()
    await message.answer("Ищу инструмент на Мосбирже…")
    try:
        rows = await moex.search(query)
        best = moex.pick_best_match(query, rows)
        exact = False
        if best:
            needle = query.upper()
            exact = needle in {
                str(best.get("secid") or "").upper(),
                str(best.get("isin") or "").upper(),
            }
        if rows and not exact and len(rows) > 1:
            await state.clear()
            await message.answer(
                search_choices_text(query, rows),
                reply_markup=search_keyboard(rows),
            )
            await send_main(message, "Можно выбрать бумагу из списка или начать новый поиск.")
            return
        item = await load_instrument(query if not best else str(best.get("secid")))
    except InstrumentNotFound:
        await send_main(message, NOT_FOUND_TEXT)
        await state.clear()
        return
    except MoexApiError:
        logger.exception("MOEX error during search")
        await send_main(message, NOT_FOUND_TEXT)
        await state.clear()
        return
    await state.clear()
    await send_main(message, instrument_card(item))


@router.callback_query(F.data.startswith("pick:"))
async def pick_instrument(callback: CallbackQuery, state: FSMContext) -> None:
    secid = (callback.data or "").split(":", 1)[1]
    await callback.answer()
    if callback.message:
        await callback.message.answer("Загружаю карточку…")
    try:
        item = await load_instrument(secid)
    except (InstrumentNotFound, MoexApiError):
        if callback.message:
            await callback.message.answer(NOT_FOUND_TEXT, reply_markup=main_menu())
        return
    await state.clear()
    if callback.message:
        await callback.message.answer(instrument_card(item), reply_markup=main_menu())


@router.message(F.text == BTN_YIELD)
async def cmd_yield(message: Message, state: FSMContext) -> None:
    await remember_user(message)
    await state.set_state(YieldSG.ticker)
    await message.answer(
        "Расчёт доходности облигации.\nВведите тикер или ISIN облигации.",
        reply_markup=cancel_menu(),
    )


@router.message(YieldSG.ticker, F.text, ~F.text.in_(MENU_BUTTONS))
async def yield_ticker(message: Message, state: FSMContext) -> None:
    query = (message.text or "").strip()
    try:
        item = await load_instrument(query)
    except (InstrumentNotFound, MoexApiError):
        await message.answer(NOT_FOUND_TEXT)
        return
    if item.sec_type != "bond":
        await message.answer("Этот калькулятор считает доходность облигаций. Введите тикер или ISIN облигации.")
        return
    await state.update_data(instrument=item.__dict__)
    await state.set_state(YieldSG.price)
    hint = ""
    if item.last_price is not None:
        hint = (
            f"\nТекущая котировка: {item.last_price:.4f}% "
            f"({item.price_rub:.2f} руб.)."
        )
    await message.answer(
        "Введите цену покупки за 1 облигацию.\n"
        "Можно указать рубли или проценты от номинала, например `98,5%`."
        + hint,
        reply_markup=cancel_menu(),
    )


async def _store_bond_price(state: FSMContext, raw: str, instrument: Instrument) -> tuple[float | None, bool]:
    """Возвращает (цена_в_рублях, нужно_ли_уточнение_единицы)."""
    text = raw.strip()
    value = parse_number(text)
    if text.endswith("%"):
        rub = bond_price_to_rubles(value, instrument.face_value or 0.0, True)
        await state.update_data(buy_price=rub, buy_price_input=text)
        return rub, False
    if looks_like_percent_quote(value, instrument):
        await state.update_data(pending_price=value)
        return None, True
    await state.update_data(buy_price=value, buy_price_input=text)
    return value, False


@router.message(YieldSG.price, F.text, ~F.text.in_(MENU_BUTTONS))
async def yield_price(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    instrument = Instrument(**data["instrument"])
    try:
        price, need_unit = await _store_bond_price(state, message.text or "", instrument)
    except ValueError:
        await message.answer("Не понял цену. Пример: `165,37` или `23,5%`.")
        return
    if need_unit:
        await state.set_state(YieldSG.price_unit)
        face = instrument.face_value or 0
        pending = (await state.get_data())["pending_price"]
        as_rub = bond_price_to_rubles(pending, face, True)
        await message.answer(
            f"Число `{pending}` похоже на котировку в процентах от номинала.\n"
            f"Это {as_rub:.2f} руб. при номинале {face:.2f} руб. Как учитывать цену?",
            reply_markup=confirm_percent_keyboard(),
        )
        return
    await _ask_yield_nkd(message, state, instrument)


@router.callback_query(YieldSG.price_unit, F.data.in_({"price:pct", "price:rub"}))
async def yield_price_unit(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    instrument = Instrument(**data["instrument"])
    pending = float(data["pending_price"])
    if callback.data == "price:pct":
        price = bond_price_to_rubles(pending, instrument.face_value or 0.0, True)
    else:
        price = pending
    await state.update_data(buy_price=price)
    await callback.answer()
    if callback.message:
        await _ask_yield_nkd(callback.message, state, instrument)


async def _ask_yield_nkd(message: Message, state: FSMContext, instrument: Instrument) -> None:
    await state.set_state(YieldSG.nkd)
    hint = ""
    if instrument.accrued_int is not None:
        hint = f"\nТекущий НКД с биржи: {instrument.accrued_int:.2f} руб. Можно отправить это число или своё."
    await message.answer(
        "Введите НКД на дату покупки в рублях на 1 облигацию." + hint,
        reply_markup=cancel_menu(),
    )


@router.message(YieldSG.nkd, F.text, ~F.text.in_(MENU_BUTTONS))
async def yield_nkd(message: Message, state: FSMContext) -> None:
    try:
        nkd = parse_number(message.text or "")
    except ValueError:
        await message.answer("Введите НКД числом, например `6,69`.")
        return
    await state.update_data(nkd=nkd)
    await state.set_state(YieldSG.quantity)
    await message.answer("Введите количество облигаций.", reply_markup=cancel_menu())


@router.message(YieldSG.quantity, F.text, ~F.text.in_(MENU_BUTTONS))
async def yield_quantity(message: Message, state: FSMContext) -> None:
    try:
        qty = parse_number(message.text or "")
        if qty <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Количество должно быть положительным числом.")
        return
    await state.update_data(quantity=qty)
    await state.set_state(YieldSG.commission)
    await message.answer(
        "Введите комиссию брокера: `0,05%` или сумму в рублях, например `15`.\n"
        "Если комиссии нет, отправьте `0`.",
        reply_markup=cancel_menu(),
    )


@router.message(YieldSG.commission, F.text, ~F.text.in_(MENU_BUTTONS))
async def yield_commission(message: Message, state: FSMContext) -> None:
    try:
        value, unit = parse_commission(message.text or "")
    except ValueError:
        await message.answer("Не понял комиссию. Пример: `0,05%` или `12,5`.")
        return
    await state.update_data(commission_value=value, commission_unit=unit)
    await state.set_state(YieldSG.trade_date)
    await message.answer(
        "Введите дату сделки в формате `YYYY-MM-DD` или нажмите «Сегодня».",
        reply_markup=today_keyboard(),
    )


async def _ask_yield_tax(message: Message, state: FSMContext, trade_date: str) -> None:
    await state.update_data(trade_date=trade_date)
    await state.set_state(YieldSG.tax)
    await message.answer(
        "Учесть НДФЛ 13%?\n"
        "Это упрощённый расчёт: налог считается как 13% с положительной ожидаемой прибыли, "
        "без сальдирования убытков и льгот.",
        reply_markup=tax_keyboard(),
    )


@router.callback_query(YieldSG.trade_date, F.data == "date:today")
async def yield_date_today(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if callback.message:
        await _ask_yield_tax(callback.message, state, date.today().isoformat())


@router.message(YieldSG.trade_date, F.text, ~F.text.in_(MENU_BUTTONS))
async def yield_date_text(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if raw.lower() in {"сегодня", "today"}:
        await _ask_yield_tax(message, state, date.today().isoformat())
        return
    try:
        parsed = parse_date(raw)
    except ValueError:
        await message.answer("Дата должна быть в формате `YYYY-MM-DD`, например `2026-12-28`.")
        return
    await _ask_yield_tax(message, state, parsed.isoformat())


@router.callback_query(YieldSG.tax, F.data.in_({"tax:yes", "tax:no"}))
async def yield_tax(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    instrument = Instrument(**data["instrument"])
    tax_enabled = callback.data == "tax:yes"
    buy_price = float(data["buy_price"])
    nkd = float(data["nkd"])
    qty = float(data["quantity"])
    deal_amount = (buy_price + nkd) * qty
    commission_rub = commission_in_rubles(
        deal_amount, float(data["commission_value"]), data["commission_unit"]
    )
    annual = annual_coupon_rub(
        instrument.face_value or 0.0,
        instrument.coupon_percent,
        instrument.coupon_value,
        instrument.coupon_frequency,
    )
    maturity = instrument.mat_date or date.today().isoformat()
    result = calculate_bond_deal(
        face_value=instrument.face_value or 0.0,
        buy_price_rub=buy_price,
        nkd_buy=nkd,
        quantity=qty,
        commission_rub=commission_rub,
        trade_date=data["trade_date"],
        maturity=maturity,
        current_clean_price=instrument.price_rub or buy_price,
        current_nkd=instrument.accrued_int or 0.0,
        annual_coupon=annual,
        coupons=instrument.coupons,
        moex_ytm_pct=instrument.ytm,
        tax_enabled=tax_enabled,
        tax_rate=TAX_RATE,
    )
    await callback.answer()
    await state.clear()
    if callback.message:
        await callback.message.answer(
            bond_yield_card(instrument, result, tax_enabled),
            reply_markup=main_menu(),
        )


@router.message(Command("add"))
@router.message(F.text == BTN_ADD)
async def cmd_add(message: Message, state: FSMContext) -> None:
    await remember_user(message)
    await state.set_state(AddSG.side)
    await message.answer("Выберите тип сделки.", reply_markup=side_keyboard())
    await message.answer("Для отмены нажмите «Отмена».", reply_markup=cancel_menu())


@router.callback_query(AddSG.side, F.data.in_({"side:buy", "side:sell"}))
async def add_side(callback: CallbackQuery, state: FSMContext) -> None:
    side = "buy" if callback.data == "side:buy" else "sell"
    await state.update_data(side=side)
    await state.set_state(AddSG.ticker)
    await callback.answer()
    if callback.message:
        await callback.message.answer("Введите тикер или ISIN.", reply_markup=cancel_menu())


@router.message(AddSG.ticker, F.text, ~F.text.in_(MENU_BUTTONS))
async def add_ticker(message: Message, state: FSMContext) -> None:
    try:
        item = await load_instrument((message.text or "").strip())
    except (InstrumentNotFound, MoexApiError):
        await message.answer(NOT_FOUND_TEXT)
        return
    await state.update_data(instrument=item.__dict__)
    await state.set_state(AddSG.quantity)
    await message.answer(
        f"Инструмент: {md(item.shortname)} (`{md(item.secid)}`), тип: {md(item.type_label)}.\n"
        "Введите количество.",
        reply_markup=cancel_menu(),
    )


@router.message(AddSG.quantity, F.text, ~F.text.in_(MENU_BUTTONS))
async def add_quantity(message: Message, state: FSMContext) -> None:
    try:
        qty = parse_number(message.text or "")
        if qty <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Количество должно быть положительным числом.")
        return
    data = await state.get_data()
    instrument = Instrument(**data["instrument"])
    if data["side"] == "sell":
        user_id = message.from_user.id if message.from_user else 0
        report_qty = await _current_qty(user_id, instrument.secid)
        if qty > report_qty + 1e-9:
            await message.answer(
                f"Нельзя продать больше, чем есть в портфеле. Сейчас: {report_qty:g} шт."
            )
            return
    await state.update_data(quantity=qty)
    await state.set_state(AddSG.price)
    hint = ""
    if instrument.sec_type == "bond" and instrument.last_price is not None:
        hint = (
            f"\nТекущая котировка: {instrument.last_price:.4f}% "
            f"({instrument.price_rub:.2f} руб.). Можно указать проценты со знаком %."
        )
    elif instrument.price_rub is not None:
        hint = f"\nТекущая цена: {instrument.price_rub:.2f} руб."
    await message.answer("Введите цену сделки за 1 бумагу." + hint, reply_markup=cancel_menu())


async def _current_qty(user_id: int, ticker: str) -> float:
    transactions = await db.list_transactions(user_id)
    qty = 0.0
    for tx in transactions:
        if tx.get("ticker") != ticker:
            continue
        if tx["tx_type"] == "buy":
            qty += float(tx["quantity"] or 0)
        elif tx["tx_type"] == "sell":
            qty -= float(tx["quantity"] or 0)
    return qty


@router.message(AddSG.price, F.text, ~F.text.in_(MENU_BUTTONS))
async def add_price(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    instrument = Instrument(**data["instrument"])
    raw = message.text or ""
    try:
        if instrument.sec_type == "bond":
            price, need_unit = await _store_bond_price(state, raw, instrument)
            if need_unit:
                await state.set_state(AddSG.price_unit)
                pending = (await state.get_data())["pending_price"]
                as_rub = bond_price_to_rubles(pending, instrument.face_value or 0.0, True)
                await message.answer(
                    f"Число `{pending}` похоже на проценты от номинала "
                    f"({as_rub:.2f} руб.). Как учитывать цену?",
                    reply_markup=confirm_percent_keyboard(),
                )
                return
        else:
            price = parse_number(raw)
            await state.update_data(buy_price=price)
    except ValueError:
        await message.answer("Не понял цену. Введите число.")
        return
    await _ask_add_commission(message, state)


@router.callback_query(AddSG.price_unit, F.data.in_({"price:pct", "price:rub"}))
async def add_price_unit(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    instrument = Instrument(**data["instrument"])
    pending = float(data["pending_price"])
    price = (
        bond_price_to_rubles(pending, instrument.face_value or 0.0, True)
        if callback.data == "price:pct"
        else pending
    )
    await state.update_data(buy_price=price)
    await callback.answer()
    if callback.message:
        await _ask_add_commission(callback.message, state)


async def _ask_add_commission(message: Message, state: FSMContext) -> None:
    await state.set_state(AddSG.commission)
    await message.answer(
        "Введите комиссию: `0,05%` или рубли. Если комиссии нет — `0`.",
        reply_markup=cancel_menu(),
    )


@router.message(AddSG.commission, F.text, ~F.text.in_(MENU_BUTTONS))
async def add_commission(message: Message, state: FSMContext) -> None:
    try:
        value, unit = parse_commission(message.text or "")
    except ValueError:
        await message.answer("Не понял комиссию. Пример: `0,05%` или `12`.")
        return
    await state.update_data(commission_value=value, commission_unit=unit)
    await state.set_state(AddSG.trade_date)
    await message.answer(
        "Введите дату сделки `YYYY-MM-DD` или нажмите «Сегодня». По умолчанию можно выбрать сегодня.",
        reply_markup=today_keyboard(),
    )


async def _after_add_date(message: Message, state: FSMContext, trade_date: str) -> None:
    data = await state.get_data()
    instrument = Instrument(**data["instrument"])
    await state.update_data(trade_date=trade_date)
    if instrument.sec_type == "bond":
        await state.set_state(AddSG.nkd)
        hint = ""
        if instrument.accrued_int is not None:
            hint = f"\nТекущий НКД: {instrument.accrued_int:.2f} руб."
        await message.answer(
            "Введите НКД на дату сделки в рублях на 1 облигацию." + hint,
            reply_markup=cancel_menu(),
        )
        return
    await _save_trade(message, state, nkd=0.0)


@router.callback_query(AddSG.trade_date, F.data == "date:today")
async def add_date_today(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if callback.message:
        await _after_add_date(callback.message, state, date.today().isoformat())


@router.message(AddSG.trade_date, F.text, ~F.text.in_(MENU_BUTTONS))
async def add_date_text(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if raw.lower() in {"сегодня", "today"}:
        await _after_add_date(message, state, date.today().isoformat())
        return
    try:
        parsed = parse_date(raw)
    except ValueError:
        await message.answer("Дата должна быть в формате `YYYY-MM-DD`.")
        return
    await _after_add_date(message, state, parsed.isoformat())


@router.message(AddSG.nkd, F.text, ~F.text.in_(MENU_BUTTONS))
async def add_nkd(message: Message, state: FSMContext) -> None:
    try:
        nkd = parse_number(message.text or "")
    except ValueError:
        await message.answer("Введите НКД числом.")
        return
    await _save_trade(message, state, nkd=nkd)


async def _save_trade(message: Message, state: FSMContext, nkd: float) -> None:
    data = await state.get_data()
    instrument = Instrument(**data["instrument"])
    user = message.from_user
    if user is None:
        await send_main(message, "Не удалось определить пользователя.")
        await state.clear()
        return
    qty = float(data["quantity"])
    price = float(data["buy_price"])
    deal_amount = (price + nkd) * qty
    commission = commission_in_rubles(deal_amount, float(data["commission_value"]), data["commission_unit"])
    tx_id = await db.add_transaction(
        {
            "user_id": user.id,
            "tx_type": data["side"],
            "ticker": instrument.secid,
            "isin": instrument.isin,
            "quantity": qty,
            "price": price,
            "commission": commission,
            "trade_date": data.get("trade_date") or date.today().isoformat(),
            "accrued": nkd,
            "status": "active",
        }
    )
    await db.upsert_security(instrument.as_security_row())
    side_label = "покупка" if data["side"] == "buy" else "продажа"
    await state.clear()
    await send_main(
        message,
        "*Сделка сохранена*\n\n"
        f"*ID:* `{tx_id}`\n"
        f"*Тип:* {side_label}\n"
        f"*Тикер:* `{md(instrument.secid)}`\n"
        f"*Количество:* {qty:g}\n"
        f"*Цена:* {price:.4f} руб.\n"
        f"*Комиссия:* {commission:.2f} руб.\n"
        f"*Дата:* {data.get('trade_date')}\n"
        f"*НКД:* {nkd:.4f} руб.\n"
        f"*Статус:* active",
    )


@router.message(Command("portfolio"))
@router.message(F.text == BTN_PORTFOLIO)
async def cmd_portfolio(message: Message, state: FSMContext) -> None:
    await state.clear()
    await remember_user(message)
    if not message.from_user:
        return
    await message.answer("Собираю портфель и обновляю котировки…")
    try:
        _, report = await build_user_report(message.from_user.id)
    except MoexApiError:
        await send_main(message, "Не удалось обновить котировки. Попробуйте позже.")
        return
    text = portfolio_card(report)
    if len(text) > 4000:
        text = text[:3990] + "\n…"
    await send_main(message, text)


@router.message(Command("export"))
@router.message(F.text == BTN_EXPORT)
async def cmd_export(message: Message, state: FSMContext) -> None:
    await state.clear()
    await remember_user(message)
    if not message.from_user:
        return
    transactions, report = await build_user_report(message.from_user.id)
    csv_text = report_to_csv(report)
    flows = cashflows_for_excel(
        transactions,
        report.securities_value + report.income_total + max(report.cash, 0),
    )
    md_table = ["*Экспорт портфеля*", "", "Скопируйте CSV ниже в Excel.", "", "```", csv_text, "```"]
    await message.answer("\n".join(md_table), reply_markup=main_menu())
    await message.answer(
        "*Потоки для XIRR / ЧИСТВНДОХ*\n\n```\n" + flows + "\n```",
        reply_markup=main_menu(),
    )


@router.message(F.text == BTN_EXCEL)
async def cmd_excel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await send_main(message, excel_help_text())


@router.message(F.text == BTN_DEPOSIT)
async def cmd_deposit(message: Message, state: FSMContext) -> None:
    await remember_user(message)
    await state.set_state(CashSG.amount)
    await state.update_data(cash_side="deposit")
    await message.answer("Введите сумму пополнения в рублях.", reply_markup=cancel_menu())


@router.message(F.text == BTN_WITHDRAW)
async def cmd_withdraw(message: Message, state: FSMContext) -> None:
    await remember_user(message)
    await state.set_state(CashSG.amount)
    await state.update_data(cash_side="withdraw")
    await message.answer("Введите сумму вывода в рублях.", reply_markup=cancel_menu())


@router.message(CashSG.amount, F.text, ~F.text.in_(MENU_BUTTONS))
async def cash_amount(message: Message, state: FSMContext) -> None:
    try:
        amount = parse_number(message.text or "")
        if amount <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Сумма должна быть положительным числом.")
        return
    await state.update_data(amount=amount)
    await state.set_state(CashSG.trade_date)
    await message.answer(
        "Введите дату `YYYY-MM-DD` или нажмите «Сегодня».",
        reply_markup=today_keyboard(),
    )


async def _save_cash(message: Message, state: FSMContext, trade_date: str) -> None:
    data = await state.get_data()
    user = message.from_user
    if user is None:
        return
    amount = float(data["amount"])
    tx_id = await db.add_transaction(
        {
            "user_id": user.id,
            "tx_type": data["cash_side"],
            "ticker": "CASH",
            "quantity": amount,
            "price": amount,
            "commission": 0,
            "trade_date": trade_date,
            "accrued": 0,
            "status": "active",
            "note": "cash",
        }
    )
    label = "Пополнение" if data["cash_side"] == "deposit" else "Вывод"
    await state.clear()
    await send_main(
        message,
        f"*{label} сохранено*\n\n*ID:* `{tx_id}`\n*Сумма:* {amount:.2f} руб.\n*Дата:* {trade_date}",
    )


@router.callback_query(CashSG.trade_date, F.data == "date:today")
async def cash_date_today(callback: CallbackQuery, state: FSMContext) -> None:
    await callback.answer()
    if callback.message:
        await _save_cash(callback.message, state, date.today().isoformat())


@router.message(CashSG.trade_date, F.text, ~F.text.in_(MENU_BUTTONS))
async def cash_date_text(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if raw.lower() in {"сегодня", "today"}:
        await _save_cash(message, state, date.today().isoformat())
        return
    try:
        parsed = parse_date(raw)
    except ValueError:
        await message.answer("Дата должна быть в формате `YYYY-MM-DD`.")
        return
    await _save_cash(message, state, parsed.isoformat())


@router.message(StateFilter(None), F.text.regexp(r"^[A-Za-z0-9._-]{2,20}$"))
async def quick_find(message: Message, state: FSMContext) -> None:
    """Если пользователь просто прислал тикер вне диалога — сразу ищем бумагу."""
    query = (message.text or "").strip()
    if query.startswith("/"):
        return
    try:
        item = await load_instrument(query)
    except (InstrumentNotFound, MoexApiError):
        await send_main(message, NOT_FOUND_TEXT)
        return
    await send_main(message, instrument_card(item))


@router.message()
async def fallback(message: Message) -> None:
    await send_main(message, "Не понял сообщение. Выберите действие в меню или отправьте /help.")


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    return dp


def build_bot() -> Bot:
    if not BOT_TOKEN or BOT_TOKEN.startswith("123456"):
        raise SystemExit(
            "Не задан BOT_TOKEN. Скопируйте .env.example в .env и укажите токен бота от @BotFather."
        )
    return Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.MARKDOWN))


async def on_startup(bot: Bot) -> None:
    await db.init_async()
    await moex.start()
    if WEBHOOK_BASE:
        webhook_url = f"{WEBHOOK_BASE}{WEBHOOK_PATH}"
        await bot.set_webhook(
            webhook_url,
            secret_token=WEBHOOK_SECRET or None,
            drop_pending_updates=False,
        )
        logger.info("Webhook set: %s", webhook_url)
    else:
        await bot.delete_webhook(drop_pending_updates=False)
        logger.info("Polling mode")


async def on_shutdown(bot: Bot) -> None:
    await moex.close()
    await bot.session.close()


async def run_polling() -> None:
    bot = build_bot()
    dp = build_dispatcher()
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    await dp.start_polling(bot)


def run_webhook() -> None:
    from aiohttp import web
    from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

    bot = build_bot()
    dp = build_dispatcher()
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    app = web.Application()

    async def health(_: web.Request) -> web.Response:
        return web.Response(text="ok")

    app.router.add_get("/health", health)
    SimpleRequestHandler(
        dispatcher=dp,
        bot=bot,
        secret_token=WEBHOOK_SECRET or None,
    ).register(app, path=WEBHOOK_PATH)
    setup_application(app, dp, bot=bot)
    web.run_app(app, host="0.0.0.0", port=PORT)


if __name__ == "__main__":
    if WEBHOOK_BASE:
        run_webhook()
    else:
        asyncio.run(run_polling())
