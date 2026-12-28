"""Формулы доходности, прибыли позиции и упрощённого XIRR.

Все процентные ставки в этом модуле возвращаются в процентах годовых,
если в названии функции нет суффикса _ratio.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable, Sequence


def parse_date(value: str | date | datetime) -> date:
    """Приводит дату к datetime.date. Ожидаемый строковый формат: YYYY-MM-DD."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.strptime(value.strip(), "%Y-%m-%d").date()


def days_between(start: str | date, end: str | date) -> int:
    """Число календарных дней между датами, минимум 1 чтобы не делить на ноль."""
    delta = (parse_date(end) - parse_date(start)).days
    return max(delta, 1)


def commission_in_rubles(deal_amount: float, commission: float, unit: str) -> float:
    """Переводит комиссию в рубли.

    unit = 'percent' — комиссия задана в процентах от суммы сделки.
    unit = 'rub'     — комиссия уже в рублях.
    """
    if unit == "percent":
        return deal_amount * commission / 100.0
    return commission


def bond_price_to_rubles(price: float, face_value: float, quoted_in_percent: bool) -> float:
    """Переводит цену облигации в рубли за 1 бумагу.

    На Мосбирже облигации котируются в процентах от номинала:
        цена_руб = цена_% / 100 * номинал.
    Акции и фонды уже торгуются в рублях.
    """
    if quoted_in_percent:
        return price / 100.0 * face_value
    return price


def annual_coupon_rub(face_value: float, coupon_percent: float | None, coupon_value: float | None,
                      coupon_frequency: float | None) -> float | None:
    """Годовой купон в рублях на одну облигацию.

    Если известна ставка купона:
        годовой_купон = номинал * ставка_% / 100.
    Иначе, если известны сумма одного купона и число выплат в год:
        годовой_купон = купон * частота.
    """
    if coupon_percent is not None and face_value:
        return face_value * coupon_percent / 100.0
    if coupon_value is not None and coupon_frequency:
        return coupon_value * coupon_frequency
    return None


def current_yield(annual_coupon: float, clean_price_rub: float) -> float | None:
    """Текущая доходность облигации.

    Текущая доходность = (годовой купон в рублях / текущая цена) × 100%.
    Цена берётся чистая, без НКД — так показатель сравнивают с купонной ставкой.
    """
    if clean_price_rub <= 0:
        return None
    return annual_coupon / clean_price_rub * 100.0


def simple_ytm(
    face_value: float,
    buy_price_rub: float,
    coupons_for_period: float,
    days_to_maturity: int,
) -> float | None:
    """Упрощённая доходность к погашению (оценка, без реинвестирования).

    Простая YTM ≈ ((номинал − цена покупки + купоны за период) / цена покупки)
                   × (365 / дней до погашения) × 100%.

    Это линейная оценка: прибыль за весь срок «растягивается» на год.
    Точная YTM решает уравнение dirty_price = Σ CF_t / (1+y)^(t/365)
    и удобнее считается в Excel функцией ДОХОД / YIELD.
    """
    if buy_price_rub <= 0 or days_to_maturity <= 0:
        return None
    total_profit = face_value - buy_price_rub + coupons_for_period
    holding_return = total_profit / buy_price_rub
    return holding_return * (365.0 / days_to_maturity) * 100.0


def remaining_coupons_sum(
    coupons: Sequence[dict],
    settlement: str | date,
    maturity: str | date | None = None,
) -> float:
    """Сумма ещё не выплаченных купонов после даты расчёта.

    coupons — список словарей с ключами coupondate и value (или value_rub).
    Купон в дату расчёта уже не включаем: покупатель его, как правило, не получит,
    если отсечка прошла, а НКД как раз компенсирует продавцу накопленную часть.
    """
    start = parse_date(settlement)
    end = parse_date(maturity) if maturity else None
    total = 0.0
    for coupon in coupons:
        raw_date = coupon.get("coupondate") or coupon.get("date")
        if not raw_date or raw_date in {"0000-00-00", "None"}:
            continue
        coupon_date = parse_date(str(raw_date)[:10])
        if coupon_date <= start:
            continue
        if end and coupon_date > end:
            continue
        value = coupon.get("value_rub")
        if value is None:
            value = coupon.get("value")
        if value is None:
            continue
        total += float(value)
    return total


def estimate_coupons_for_period(
    annual_coupon: float | None,
    days_to_maturity: int,
    coupons: Sequence[dict] | None = None,
    settlement: str | date | None = None,
    maturity: str | date | None = None,
) -> float:
    """Купоны за оставшийся срок: сначала календарь выплат, иначе линейная оценка.

    Линейная оценка: годовой_купон × дни_до_погашения / 365.
    """
    if coupons and settlement:
        scheduled = remaining_coupons_sum(coupons, settlement, maturity)
        if scheduled > 0:
            return scheduled
    if annual_coupon is None:
        return 0.0
    return annual_coupon * days_to_maturity / 365.0


def dirty_price(clean_price_rub: float, accrued_interest: float) -> float:
    """Грязная цена = чистая цена + НКД. Именно её платит покупатель облигации."""
    return clean_price_rub + accrued_interest


def apply_tax(profit: float, tax_rate: float = 0.13) -> tuple[float, float]:
    """Упрощённый НДФЛ: налог берётся только с положительной прибыли.

    Возвращает (налог, прибыль_после_налога).
    Это учебная оценка: реальная база зависит от сальдирования, льгот ИИС
    и удержания налога брокером.
    """
    if profit <= 0:
        return 0.0, profit
    tax = profit * tax_rate
    return tax, profit - tax


def position_pnl(current_value: float, invested: float) -> tuple[float, float | None]:
    """Прибыль/убыток позиции в рублях и процентах.

    PnL_руб = текущая стоимость − вложено.
    PnL_%   = PnL_руб / вложено × 100%.
    """
    pnl = current_value - invested
    if invested == 0:
        return pnl, None
    return pnl, pnl / invested * 100.0


def weighted_average(values: Iterable[tuple[float, float]]) -> float | None:
    """Средневзвешенное значение.

    На вход пары (значение, вес). Вес обычно равен стоимости позиции.
    """
    total_weight = 0.0
    total = 0.0
    for value, weight in values:
        if weight <= 0:
            continue
        total += value * weight
        total_weight += weight
    if total_weight == 0:
        return None
    return total / total_weight


def xirr(cashflows: Sequence[tuple[date | str, float]], guess: float = 0.1) -> float | None:
    """Упрощённый XIRR / ЧИСТВНДОХ методом Ньютона.

    Ищем годовую ставку r, при которой чистая приведённая стоимость равна нулю:

        Σ CF_i / (1 + r) ^ (дней_i / 365) = 0.

    Знак потоков с точки зрения инвестора:
        покупка / пополнение  — отрицательный поток (деньги ушли);
        продажа / вывод       — положительный поток;
        текущая стоимость портфеля на сегодня — положительный терминальный поток.

    Если потоки одного знака или метод не сошёлся, возвращаем None.
    Точный расчёт можно повторить в Excel: =ЧИСТВНДОХ(суммы; даты) / =XIRR().
    """
    flows = [(parse_date(dt), float(amount)) for dt, amount in cashflows if amount]
    if len(flows) < 2:
        return None
    if not any(amount > 0 for _, amount in flows) or not any(amount < 0 for _, amount in flows):
        return None

    flows.sort(key=lambda item: item[0])
    t0 = flows[0][0]
    rate = guess

    for _ in range(80):
        npv = 0.0
        d_npv = 0.0
        for dt, amount in flows:
            years = (dt - t0).days / 365.0
            denom = (1.0 + rate) ** years
            if denom == 0:
                return None
            npv += amount / denom
            if years != 0:
                d_npv -= years * amount / ((1.0 + rate) ** (years + 1.0))
        if abs(d_npv) < 1e-12:
            break
        next_rate = rate - npv / d_npv
        if next_rate <= -0.999999:
            next_rate = -0.999999
        if abs(next_rate - rate) < 1e-8:
            return next_rate * 100.0
        rate = next_rate

    # Проверяем, что последнее приближение достаточно близко к нулю NPV.
    npv = 0.0
    for dt, amount in flows:
        years = (dt - t0).days / 365.0
        npv += amount / ((1.0 + rate) ** years)
    if abs(npv) < 1e-3:
        return rate * 100.0
    return None


def newton_ytm(
    dirty_price_rub: float,
    cashflows: Sequence[tuple[date | str, float]],
    guess: float = 0.1,
) -> float | None:
    """Более точная YTM: цена равна сумме дисконтированных купонов и номинала.

    dirty_price = Σ CF_t / (1+y)^(дней/365).
    Для облигации это тот же XIRR, где первый поток = −грязная цена покупки.
    """
    if dirty_price_rub <= 0 or not cashflows:
        return None
    first_date = min(parse_date(dt) for dt, _ in cashflows)
    flows = [(first_date, -dirty_price_rub), *[(parse_date(dt), amt) for dt, amt in cashflows]]
    return xirr(flows, guess=guess)


@dataclass
class BondYieldResult:
    """Результат калькулятора доходности облигации."""

    invested: float
    current_clean_value: float
    current_dirty_value: float
    redemption_value: float
    coupons_remaining: float
    expected_profit: float
    current_yield_pct: float | None
    simple_ytm_pct: float | None
    moex_ytm_pct: float | None
    tax: float
    profit_after_tax: float
    annual_coupon: float | None
    days_to_maturity: int
    used_dirty_price: bool


def calculate_bond_deal(
    *,
    face_value: float,
    buy_price_rub: float,
    nkd_buy: float,
    quantity: float,
    commission_rub: float,
    trade_date: str | date,
    maturity: str | date,
    current_clean_price: float,
    current_nkd: float,
    annual_coupon: float | None,
    coupons: Sequence[dict] | None = None,
    moex_ytm_pct: float | None = None,
    tax_enabled: bool = False,
    tax_rate: float = 0.13,
) -> BondYieldResult:
    """Считает доходность и ожидаемый финансовый результат сделки с облигацией.

    Вложено = (цена покупки + НКД покупки) × количество + комиссия.
    Ожидаемая сумма к погашению = номинал × количество + оставшиеся купоны × количество.
    Прибыль = сумма к погашению − вложено.
    Текущая стоимость позиции = (текущая чистая цена + текущий НКД) × количество.
    """
    qty = float(quantity)
    invested_per_bond = dirty_price(buy_price_rub, nkd_buy)
    invested = invested_per_bond * qty + commission_rub
    days = days_between(trade_date, maturity)
    coupons_left = estimate_coupons_for_period(
        annual_coupon,
        days,
        coupons=coupons,
        settlement=trade_date,
        maturity=maturity,
    )
    redemption_value = (face_value + coupons_left) * qty
    expected_profit = redemption_value - invested
    current_clean_value = current_clean_price * qty
    current_dirty_value = dirty_price(current_clean_price, current_nkd) * qty

    cy = current_yield(annual_coupon, current_clean_price) if annual_coupon is not None else None
    # Для простой YTM в знаменателе используем грязную цену покупки:
    # инвестор реально платит clean + НКД.
    ytm = simple_ytm(face_value, invested_per_bond, coupons_left, days)
    tax, profit_after_tax = apply_tax(expected_profit, tax_rate) if tax_enabled else (0.0, expected_profit)

    return BondYieldResult(
        invested=invested,
        current_clean_value=current_clean_value,
        current_dirty_value=current_dirty_value,
        redemption_value=redemption_value,
        coupons_remaining=coupons_left * qty,
        expected_profit=expected_profit,
        current_yield_pct=cy,
        simple_ytm_pct=ytm,
        moex_ytm_pct=moex_ytm_pct,
        tax=tax,
        profit_after_tax=profit_after_tax,
        annual_coupon=annual_coupon,
        days_to_maturity=days,
        used_dirty_price=True,
    )
