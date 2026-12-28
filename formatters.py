"""Markdown-карточки для ответов бота."""

from __future__ import annotations

from datetime import date

from calculations import annual_coupon_rub, current_yield
from moex_api import Instrument
from portfolio import PortfolioReport


def md(text: object) -> str:
    """Экранирует символы, которые ломают Markdown Telegram."""
    value = "" if text is None else str(text)
    for char in ("_", "*", "`", "["):
        value = value.replace(char, f"\\{char}")
    return value


def fmt_money(value: float | None, digits: int = 2) -> str:
    if value is None:
        return "н/д"
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def fmt_pct(value: float | None, digits: int = 2) -> str:
    if value is None:
        return "н/д"
    return f"{value:.{digits}f}%".replace(".", ",")


def fmt_qty(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return text or "0"


def instrument_card(item: Instrument) -> str:
    lines = [
        "*Карточка инструмента*",
        "",
        f"*Тип:* {md(item.type_label)}",
        f"*Тикер:* `{md(item.secid)}`",
        f"*ISIN:* `{md(item.isin or 'н/д')}`",
        f"*Наименование:* {md(item.name)}",
        f"*Кратко:* {md(item.shortname)}",
    ]
    if item.quoted_in_percent:
        lines.append(
            f"*Текущая цена:* {fmt_money(item.last_price, 4)}% "
            f"({fmt_money(item.price_rub)} руб. за 1 шт.)"
        )
        lines.append("_На Мосбирже облигации котируются в процентах от номинала._")
    else:
        lines.append(f"*Текущая цена:* {fmt_money(item.price_rub)} руб.")
    if item.prev_price is not None:
        suffix = "%" if item.quoted_in_percent else " руб."
        lines.append(f"*Предыдущее закрытие:* {fmt_money(item.prev_price, 4)}{suffix}")
    if item.board:
        lines.append(f"*Режим торгов:* `{md(item.board)}`")

    if item.sec_type == "bond":
        annual = annual_coupon_rub(
            item.face_value or 0.0,
            item.coupon_percent,
            item.coupon_value,
            item.coupon_frequency,
        )
        cy = current_yield(annual, item.price_rub) if annual and item.price_rub else None
        lines.extend(
            [
                "",
                "*Параметры облигации*",
                f"*Номинал:* {fmt_money(item.face_value)} руб.",
                f"*Погашение:* {md(item.mat_date or 'н/д')}",
                f"*Ставка купона:* {fmt_pct(item.coupon_percent)}",
                f"*Купон:* {fmt_money(item.coupon_value)} руб.",
                f"*Выплат в год:* {md(item.coupon_frequency or 'н/д')}",
                f"*Следующий купон:* {md(item.next_coupon or 'н/д')}",
                f"*НКД:* {fmt_money(item.accrued_int)} руб.",
                f"*Доходность к погашению (YTM, Мосбиржа):* {fmt_pct(item.ytm)}",
                f"*Текущая доходность:* {fmt_pct(cy)}",
            ]
        )
        if item.duration is not None:
            lines.append(f"*Дюрация:* {fmt_money(item.duration, 0)} дн.")
        if item.offer_date:
            lines.append(f"*Оферта:* {md(item.offer_date)}")
        if item.ytm is None:
            lines.extend(
                [
                    "",
                    "YTM в API сейчас нет. Упрощённая оценка:",
                    "`((номинал − цена + купоны) / цена) × (365 / дней) × 100%`",
                    "Точный расчёт: кнопка «Подробнее в Excel».",
                ]
            )
    elif item.sec_type == "share":
        lines.extend(
            [
                "",
                "*Дивиденды*",
                f"*Последний дивиденд:* {fmt_money(item.last_dividend)} руб.",
                f"*Дата отсечки:* {md(item.last_dividend_date or 'н/д')}",
                f"*Дивидендная доходность (оценка):* {fmt_pct(item.dividend_yield)}",
            ]
        )
        if item.dividend_yield is None:
            lines.append(
                "Данных о дивидендах нет. Формула: "
                "`див. доходность = дивиденды за 12 мес. / цена × 100%`."
            )
    else:
        lines.append("")
        lines.append("Для фонда доступны тип, название и текущая цена пая.")

    if item.updated:
        lines.append("")
        lines.append(f"_Обновлено: {md(item.updated)}_")
    lines.append(f"_Источник цены: {md(item.price_source)}_")
    return "\n".join(lines)


def search_choices_text(query: str, rows: list[dict]) -> str:
    lines = [f"*Результаты поиска:* `{md(query)}`", ""]
    for row in rows[:8]:
        lines.append(
            f"• `{md(row.get('secid'))}` — {md(row.get('shortname'))} "
            f"({md(row.get('isin') or 'без ISIN')})"
        )
    lines.append("")
    lines.append("Выберите инструмент кнопкой ниже или уточните тикер/ISIN.")
    return "\n".join(lines)


def bond_yield_card(item: Instrument, result, tax_enabled: bool) -> str:
    lines = [
        "*Расчёт доходности облигации*",
        "",
        f"*Инструмент:* {md(item.shortname)} (`{md(item.secid)}`)",
        f"*Ожидаемая годовая доходность:* {fmt_pct(result.simple_ytm_pct)}",
        f"*Текущая доходность:* {fmt_pct(result.current_yield_pct)}",
        f"*YTM Мосбиржи (если есть):* {fmt_pct(result.moex_ytm_pct)}",
        "",
        f"*Вложено:* {fmt_money(result.invested)} руб.",
        f"*Текущая стоимость позиции:* {fmt_money(result.current_dirty_value)} руб.",
        f"*Купоны до погашения (оценка):* {fmt_money(result.coupons_remaining)} руб.",
        f"*Сумма к погашению с купонами:* {fmt_money(result.redemption_value)} руб.",
        f"*Прибыль/убыток позиции:* {fmt_money(result.expected_profit)} руб.",
        f"*Дней до погашения:* {result.days_to_maturity}",
    ]
    if tax_enabled:
        lines.extend(
            [
                "",
                f"*НДФЛ 13% (упрощённо):* {fmt_money(result.tax)} руб.",
                f"*Прибыль после налога:* {fmt_money(result.profit_after_tax)} руб.",
                "_Это упрощённый расчёт: налог взят как 13% с положительной ожидаемой прибыли "
                "без сальдирования, льгот ИИС и брокерского удержания._",
            ]
        )
    lines.extend(
        [
            "",
            "_Простая YTM — линейная оценка. Для точной доходности используйте Excel: "
            "функция ДОХОД / YIELD или ЧИСТВНДОХ / XIRR._",
        ]
    )
    return "\n".join(lines)


def portfolio_card(report: PortfolioReport) -> str:
    if not report.positions and report.deposits == 0 and report.cash == 0:
        return (
            "*Портфель пуст*\n\n"
            "Добавьте сделку командой /add или кнопкой «Добавить сделку».\n"
            "Для учёта вводов и выводов используйте «Пополнить» и «Вывести»."
        )

    lines = [
        "*Сводка портфеля*",
        "",
        f"*Стоимость бумаг:* {fmt_money(report.securities_value)} руб.",
        (
            f"*Кэш:* {fmt_money(report.cash)} руб."
            if report.deposits or report.withdrawals
            else "*Кэш:* не учитывается, пока нет пополнений и выводов"
        ),
        f"*Общая стоимость:* {fmt_money(report.total_value)} руб.",
        f"*Вложено в открытые позиции:* {fmt_money(report.invested_open)} руб.",
        f"*Нереализованная прибыль:* {fmt_money(report.unrealized_pnl)} руб.",
        f"*Реализованная прибыль:* {fmt_money(report.realized_pnl)} руб.",
        f"*Купоны/дивиденды (оценка):* {fmt_money(report.income_total)} руб.",
        f"*Средневзвешенная доходность позиций:* {fmt_pct(report.weighted_yield_pct)}",
        f"*XIRR / ЧИСТВНДОХ (упрощённо):* {fmt_pct(report.xirr_pct)}",
        "",
        "*Позиции*",
    ]
    for pos in report.positions:
        lines.extend(
            [
                "",
                f"*{md(pos.ticker)}* — {md(pos.name)}",
                f"Количество: {fmt_qty(pos.quantity)}",
                f"Средняя цена: {fmt_money(pos.avg_price)} руб.",
                f"Текущая цена: {fmt_money(pos.current_price)} руб.",
                f"Прибыль/убыток: {fmt_money(pos.pnl_rub)} руб. ({fmt_pct(pos.pnl_pct)})",
                f"Купоны/дивиденды: {fmt_money(pos.income)} руб.",
            ]
        )
        if pos.sec_type == "bond":
            lines.append(f"НКД сейчас: {fmt_money(pos.current_nkd)} руб.")
        if not pos.last_quote_ok:
            lines.append("_Котировка сейчас недоступна._")
    if report.missing_quotes:
        lines.append("")
        lines.append("Не удалось обновить: " + ", ".join(f"`{md(t)}`" for t in report.missing_quotes))
    lines.extend(
        [
            "",
            f"_Дата отчёта: {date.today().isoformat()}_",
            "_XIRR учитывает даты сделок и текущую стоимость. "
            "Если внесены пополнения и выводы, они становятся внешними потоками._",
        ]
    )
    return "\n".join(lines)


def excel_help_text() -> str:
    return (
        "*Подробнее в Excel*\n\n"
        "Бот считает упрощённые YTM и XIRR. Точный расчёт удобно повторить в Excel.\n\n"
        "*1. Экспорт*\n"
        "Нажмите «Экспорт отчёта» и скопируйте CSV в Excel. "
        "Разделитель — точка с запятой.\n\n"
        "*2. Точная YTM облигации*\n"
        "Русский Excel: `=ДОХОД(дата_сделки; дата_погашения; ставка; цена; 100; частота; 1)`\n"
        "Английский Excel: `=YIELD(settlement; maturity; rate; pr; redemption; frequency; basis)`\n"
        "Цена `pr` — чистая цена в процентах от номинала, как на Мосбирже.\n"
        "Для нерегулярных купонов используйте `=ЦЕНАДОХОД` / `PRICE` и `=ДОХОДПОГАШ` "
        "либо надстройку и денежные потоки.\n\n"
        "*3. XIRR / ЧИСТВНДОХ портфеля*\n"
        "Соберите два столбца: даты и суммы.\n"
        "Покупка и пополнение — отрицательные суммы, продажа и вывод — положительные.\n"
        "Последней строкой поставьте сегодняшнюю дату и текущую стоимость портфеля.\n"
        "Русский Excel: `=ЧИСТВНДОХ(суммы; даты)`\n"
        "Английский Excel: `=XIRR(values; dates)`\n\n"
        "*4. Текущая доходность*\n"
        "`= годовой купон / текущая чистая цена × 100%`\n\n"
        "После экспорта бот дополнительно пришлёт готовые потоки для XIRR."
    )


NOT_FOUND_TEXT = (
    "Не удалось найти инструмент. Проверьте тикер/ISIN или попробуйте позже"
)
