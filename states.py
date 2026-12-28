"""Состояния конечного автомата диалогов бота."""

from aiogram.fsm.state import State, StatesGroup


class FindSG(StatesGroup):
    query = State()


class YieldSG(StatesGroup):
    ticker = State()
    price = State()
    price_unit = State()
    nkd = State()
    quantity = State()
    commission = State()
    trade_date = State()
    tax = State()


class AddSG(StatesGroup):
    side = State()
    ticker = State()
    quantity = State()
    price = State()
    price_unit = State()
    commission = State()
    trade_date = State()
    nkd = State()


class CashSG(StatesGroup):
    amount = State()
    trade_date = State()
