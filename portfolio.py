"""Сборка портфеля из журнала сделок и текущих котировок."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from calculations import parse_date, position_pnl, weighted_average, xirr
from moex_api import Instrument


CASH_TICKER = "CASH"


@dataclass
class Position:
    ticker: str
    isin: str | None
    name: str
    sec_type: str
    quantity: float
    avg_price: float
    avg_nkd: float
    invested: float
    current_price: float | None
    current_nkd: float
    market_value: float | None
    pnl_rub: float | None
    pnl_pct: float | None
    income: float
    last_quote_ok: bool


@dataclass
class PortfolioReport:
    positions: list[Position] = field(default_factory=list)
    cash: float = 0.0
    securities_value: float = 0.0
    total_value: float = 0.0
    invested_open: float = 0.0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    income_total: float = 0.0
    deposits: float = 0.0
    withdrawals: float = 0.0
    weighted_yield_pct: float | None = None
    xirr_pct: float | None = None
    missing_quotes: list[str] = field(default_factory=list)


def _tx_cash_amount(tx: dict[str, Any], sec_type: str | None) -> float:
    """Денежный эффект сделки для остатка кэша.

    Покупка уменьшает кэш на clean*qty + НКД*qty + комиссия.
    Продажа увеличивает кэш на clean*qty + НКД*qty − комиссия.
    """
    qty = float(tx.get("quantity") or 0)
    price = float(tx.get("price") or 0)
    accrued = float(tx.get("accrued") or 0)
    commission = float(tx.get("commission") or 0)
    deal = price * qty + accrued * qty
    if tx["tx_type"] == "buy":
        return -(deal + commission)
    if tx["tx_type"] == "sell":
        return deal - commission
    if tx["tx_type"] == "deposit":
        return float(tx.get("price") or tx.get("quantity") or 0)
    if tx["tx_type"] == "withdraw":
        return -float(tx.get("price") or tx.get("quantity") or 0)
    return 0.0


def reconstruct_positions(transactions: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Средневзвешенная цена по методу average cost.

    При докупке:
        новая_средняя = (старая_стоимость + сумма новой покупки) / новое количество.
    При продаже количество уменьшается, средняя цена оставшихся бумаг не меняется.
    """
    books: dict[str, dict[str, Any]] = {}
    for tx in transactions:
        tx_type = tx["tx_type"]
        if tx_type not in {"buy", "sell"}:
            continue
        ticker = tx["ticker"]
        book = books.setdefault(
            ticker,
            {
                "ticker": ticker,
                "isin": tx.get("isin"),
                "quantity": 0.0,
                "cost_clean": 0.0,
                "cost_nkd": 0.0,
                "commission": 0.0,
                "realized": 0.0,
                "lots": [],  # история количества для оценки купонов/дивидендов
            },
        )
        qty = float(tx["quantity"] or 0)
        price = float(tx["price"] or 0)
        accrued = float(tx.get("accrued") or 0)
        commission = float(tx.get("commission") or 0)
        if tx_type == "buy":
            book["quantity"] += qty
            book["cost_clean"] += price * qty
            book["cost_nkd"] += accrued * qty
            book["commission"] += commission
        else:
            if book["quantity"] <= 0:
                continue
            sell_qty = min(qty, book["quantity"])
            avg_clean = book["cost_clean"] / book["quantity"]
            avg_nkd = book["cost_nkd"] / book["quantity"]
            avg_comm = book["commission"] / book["quantity"]
            proceeds = price * sell_qty + accrued * sell_qty - commission
            cost = (avg_clean + avg_nkd + avg_comm) * sell_qty
            book["realized"] += proceeds - cost
            book["quantity"] -= sell_qty
            book["cost_clean"] -= avg_clean * sell_qty
            book["cost_nkd"] -= avg_nkd * sell_qty
            book["commission"] -= avg_comm * sell_qty
        book["lots"].append(
            {
                "date": tx["trade_date"],
                "quantity": book["quantity"],
            }
        )
        if tx.get("isin"):
            book["isin"] = tx["isin"]
    return books


def quantity_on_date(book: dict[str, Any], on_date: str) -> float:
    """Количество бумаг на дату отсечки — по последнему изменению не позже этой даты."""
    qty = 0.0
    target = parse_date(on_date)
    for lot in book.get("lots") or []:
        if parse_date(lot["date"]) <= target:
            qty = float(lot["quantity"])
        else:
            break
    return qty


def estimate_income(book: dict[str, Any], instrument: Instrument | None) -> float:
    """Оценка полученных купонов или дивидендов по календарю выплат.

    Для каждой выплаты берём количество бумаг на дату отсечки и умножаем на размер выплаты.
    Это оценка: бот не знает фактических зачислений брокера и удержанный налог.
    """
    if instrument is None:
        return 0.0
    income = 0.0
    if instrument.sec_type == "bond":
        for coupon in instrument.coupons:
            coupon_date = coupon.get("coupondate")
            value = coupon.get("value_rub")
            if value is None:
                value = coupon.get("value")
            if not coupon_date or value is None:
                continue
            qty = quantity_on_date(book, str(coupon_date)[:10])
            # Купон учитываем, если бумаги уже были куплены к дате выплаты
            # и выплата уже прошла.
            if qty > 0 and parse_date(str(coupon_date)[:10]) <= date.today():
                income += float(value) * qty
        for amort in instrument.amortizations:
            amort_date = amort.get("amortdate") or amort.get("amort_date")
            value = amort.get("value_rub") or amort.get("value")
            if not amort_date or value is None:
                continue
            qty = quantity_on_date(book, str(amort_date)[:10])
            if qty > 0 and parse_date(str(amort_date)[:10]) <= date.today():
                income += float(value) * qty
    elif instrument.sec_type == "share":
        for div in instrument.dividends:
            div_date = div.get("date")
            value = div.get("value")
            if not div_date or value is None:
                continue
            qty = quantity_on_date(book, div_date)
            if qty > 0 and parse_date(div_date) <= date.today():
                income += float(value) * qty
    return income


def build_cashflows(
    transactions: list[dict[str, Any]],
    terminal_value: float,
    today: date | None = None,
) -> list[tuple[date, float]]:
    """Денежные потоки инвестора для XIRR.

    Если пользователь вносил пополнения и выводы, считаем их внешними потоками,
    а текущую стоимость портфеля (бумаги + кэш) — терминальным возвратом.
    Если пополнений нет, внешними потоками становятся сами покупки и продажи.
    """
    today = today or date.today()
    deposits = [tx for tx in transactions if tx["tx_type"] in {"deposit", "withdraw"}]
    flows: list[tuple[date, float]] = []
    if deposits:
        for tx in deposits:
            amount = float(tx.get("price") or tx.get("quantity") or 0)
            signed = -amount if tx["tx_type"] == "deposit" else amount
            flows.append((parse_date(tx["trade_date"]), signed))
    else:
        for tx in transactions:
            if tx["tx_type"] == "buy":
                amount = _tx_cash_amount(tx, None)
                flows.append((parse_date(tx["trade_date"]), amount))
            elif tx["tx_type"] == "sell":
                amount = _tx_cash_amount(tx, None)
                flows.append((parse_date(tx["trade_date"]), amount))
    if terminal_value:
        flows.append((today, terminal_value))
    return flows


def build_report(
    transactions: list[dict[str, Any]],
    quotes: dict[str, Instrument],
) -> PortfolioReport:
    books = reconstruct_positions(transactions)
    report = PortfolioReport()

    cash = 0.0
    has_cash_ops = False
    for tx in transactions:
        cash += _tx_cash_amount(tx, None)
        if tx["tx_type"] == "deposit":
            has_cash_ops = True
            report.deposits += float(tx.get("price") or tx.get("quantity") or 0)
        elif tx["tx_type"] == "withdraw":
            has_cash_ops = True
            report.withdrawals += float(tx.get("price") or tx.get("quantity") or 0)
    # Если пополнения не велись, покупки не должны показывать отрицательный «кэш».
    report.cash = cash if has_cash_ops else 0.0

    weighted_pairs: list[tuple[float, float]] = []

    for ticker, book in books.items():
        qty = float(book["quantity"])
        realized = float(book["realized"])
        report.realized_pnl += realized
        if qty <= 1e-12:
            continue
        instrument = quotes.get(ticker)
        avg_price = book["cost_clean"] / qty
        avg_nkd = book["cost_nkd"] / qty
        invested = book["cost_clean"] + book["cost_nkd"] + book["commission"]
        income = estimate_income(book, instrument)
        report.income_total += income

        current_price = instrument.price_rub if instrument else None
        current_nkd = float(instrument.accrued_int or 0) if instrument and instrument.sec_type == "bond" else 0.0
        last_ok = current_price is not None
        market_value = None
        pnl_rub = None
        pnl_pct = None
        if last_ok:
            # Для облигации в стоимость позиции включаем текущий НКД:
            # грязная цена ближе к сумме, которую можно получить при продаже.
            market_value = (current_price + current_nkd) * qty
            pnl_rub, pnl_pct = position_pnl(market_value + income, invested)
            report.securities_value += market_value
            report.unrealized_pnl += market_value - invested
            if pnl_pct is not None:
                weighted_pairs.append((pnl_pct, market_value))
        else:
            report.missing_quotes.append(ticker)

        report.positions.append(
            Position(
                ticker=ticker,
                isin=book.get("isin") or (instrument.isin if instrument else None),
                name=instrument.shortname if instrument else ticker,
                sec_type=instrument.sec_type if instrument else "other",
                quantity=qty,
                avg_price=avg_price,
                avg_nkd=avg_nkd,
                invested=invested,
                current_price=current_price,
                current_nkd=current_nkd,
                market_value=market_value,
                pnl_rub=pnl_rub,
                pnl_pct=pnl_pct,
                income=income,
                last_quote_ok=last_ok,
            )
        )
        report.invested_open += invested

    report.positions.sort(key=lambda item: item.ticker)
    report.total_value = report.securities_value + report.cash
    report.weighted_yield_pct = weighted_average(weighted_pairs)

    # Терминальная стоимость: бумаги по рынку + кэш + уже полученные купоны/дивиденды.
    # Купоны иначе оказались бы «потеряны» для XIRR, если они не заводились как пополнение.
    has_cash_ops = any(tx["tx_type"] in {"deposit", "withdraw"} for tx in transactions)
    if has_cash_ops:
        terminal = report.securities_value + report.cash + report.income_total
    else:
        # Продажи уже вернули деньги инвестору отдельными потоками,
        # поэтому в терминал кладём только открытые позиции и накопленный доход.
        terminal = report.securities_value + report.income_total
    flows = build_cashflows(transactions, terminal)
    report.xirr_pct = xirr(flows)
    return report


def report_to_csv(report: PortfolioReport) -> str:
    """CSV с точкой с запятой — так файл сразу открывается в русской локали Excel."""
    lines = [
        "Тикер;ISIN;Тип;Количество;Средняя цена;Текущая цена;Стоимость;PnL руб;PnL %;Купоны/дивиденды"
    ]
    for pos in report.positions:
        lines.append(
            ";".join(
                [
                    pos.ticker,
                    pos.isin or "",
                    pos.sec_type,
                    f"{pos.quantity:.4f}".rstrip("0").rstrip("."),
                    f"{pos.avg_price:.4f}",
                    "" if pos.current_price is None else f"{pos.current_price:.4f}",
                    "" if pos.market_value is None else f"{pos.market_value:.2f}",
                    "" if pos.pnl_rub is None else f"{pos.pnl_rub:.2f}",
                    "" if pos.pnl_pct is None else f"{pos.pnl_pct:.2f}",
                    f"{pos.income:.2f}",
                ]
            )
        )
    lines.append("")
    lines.append(f"Кэш;{report.cash:.2f}")
    lines.append(f"Стоимость бумаг;{report.securities_value:.2f}")
    lines.append(f"Итого;{report.total_value:.2f}")
    lines.append(f"XIRR %;{'' if report.xirr_pct is None else f'{report.xirr_pct:.2f}'}")
    return "\n".join(lines)


def cashflows_for_excel(transactions: list[dict[str, Any]], terminal_value: float) -> str:
    """Таблица дат и сумм, которую можно вставить в Excel для ЧИСТВНДОХ/XIRR."""
    flows = build_cashflows(transactions, terminal_value)
    lines = ["Дата;Сумма"]
    for dt, amount in flows:
        lines.append(f"{dt.isoformat()};{amount:.2f}")
    return "\n".join(lines)
