"""Асинхронные запросы к ISS Московской биржи и запасному источнику дивидендов.

Основной источник котировок: https://iss.moex.com
Дивиденды: сначала ISS, если таблицы нет — публичная страница Smart-Lab.
"""

from __future__ import annotations

import asyncio
import re
import ssl
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

import aiohttp

from config import MOEX_BASE_URL, MOEX_SSL_VERIFY, REQUEST_TIMEOUT


class InstrumentNotFound(Exception):
    """Инструмент не найден или ISS не вернул пригодные данные."""


class MoexApiError(Exception):
    """Сетевая или протокольная ошибка при обращении к источнику данных."""


SHARE_GROUPS = {"stock_shares", "stock_dr"}
BOND_GROUPS = {"stock_bonds"}
FUND_GROUPS = {"stock_ppif", "stock_etf", "stock_bonds_ppif"}
ALLOWED_GROUPS = SHARE_GROUPS | BOND_GROUPS | FUND_GROUPS

TYPE_LABELS = {
    "share": "акция",
    "bond": "облигация",
    "fund": "фонд",
}


def iss_table(payload: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """Превращает блок ISS {columns, data} в список словарей."""
    block = payload.get(name) or {}
    columns = block.get("columns") or []
    rows = block.get("data") or []
    return [dict(zip(columns, row)) for row in rows]


def _to_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_date(value: Any) -> str | None:
    if not value or str(value) in {"0000-00-00", "None"}:
        return None
    return str(value)[:10]


def classify_group(group: str | None, sec_type: str | None = None) -> str:
    group = (group or "").lower()
    sec_type = (sec_type or "").lower()
    if group in BOND_GROUPS or "bond" in sec_type:
        return "bond"
    if group in FUND_GROUPS or "ppif" in sec_type or "etf" in sec_type:
        return "fund"
    if group in SHARE_GROUPS or "share" in sec_type:
        return "share"
    return "other"


@dataclass
class Instrument:
    """Карточка инструмента, собранная из нескольких запросов ISS."""

    secid: str
    isin: str | None
    shortname: str
    name: str
    sec_type: str
    board: str | None
    market: str | None
    currency: str | None
    lot_size: float | None
    last_price: float | None
    prev_price: float | None
    price_rub: float | None
    quoted_in_percent: bool
    face_value: float | None = None
    mat_date: str | None = None
    coupon_percent: float | None = None
    coupon_value: float | None = None
    coupon_frequency: float | None = None
    coupon_period: float | None = None
    next_coupon: str | None = None
    accrued_int: float | None = None
    ytm: float | None = None
    duration: float | None = None
    offer_date: str | None = None
    dividend_yield: float | None = None
    last_dividend: float | None = None
    last_dividend_date: str | None = None
    dividends: list[dict[str, Any]] = field(default_factory=list)
    coupons: list[dict[str, Any]] = field(default_factory=list)
    amortizations: list[dict[str, Any]] = field(default_factory=list)
    price_source: str = "MOEX ISS"
    updated: str | None = None

    @property
    def type_label(self) -> str:
        return TYPE_LABELS.get(self.sec_type, self.sec_type)

    def as_security_row(self) -> dict[str, Any]:
        return {
            "secid": self.secid,
            "isin": self.isin,
            "shortname": self.shortname,
            "name": self.name,
            "sec_type": self.sec_type,
            "face_value": self.face_value,
            "mat_date": self.mat_date,
            "coupon_percent": self.coupon_percent,
            "coupon_value": self.coupon_value,
            "currency": self.currency,
            "board": self.board,
        }


class MoexClient:
    """HTTP-клиент ISS. Одна сессия aiohttp на время жизни бота."""

    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None

    async def start(self) -> None:
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
        ssl_context: ssl.SSLContext | bool
        if MOEX_SSL_VERIFY:
            ssl_context = ssl.create_default_context()
        else:
            ssl_context = False
        # На Windows aiodns иногда не достучится до DNS, поэтому берём системный резолвер.
        connector = aiohttp.TCPConnector(
            ssl=ssl_context,
            resolver=aiohttp.ThreadedResolver(),
        )
        self._session = aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            headers={"User-Agent": "Mozilla/5.0 moex-portfolio-bot/1.0"},
        )

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def _get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._session is None:
            await self.start()
        assert self._session is not None
        url = path if path.startswith("http") else f"{MOEX_BASE_URL}{path}"
        query = {"iss.meta": "off"}
        if params:
            query.update(params)
        try:
            async with self._session.get(url, params=query) as response:
                if response.status >= 400:
                    raise MoexApiError(f"HTTP {response.status} for {url}")
                return await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise MoexApiError(str(exc)) from exc

    async def _get_text(self, url: str) -> str:
        if self._session is None:
            await self.start()
        assert self._session is not None
        try:
            async with self._session.get(url) as response:
                if response.status >= 400:
                    raise MoexApiError(f"HTTP {response.status} for {url}")
                return await response.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise MoexApiError(str(exc)) from exc

    async def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        """Поиск бумаги по тикеру, ISIN или фрагменту названия."""
        payload = await self._get_json(
            "/iss/securities.json",
            {"q": query.strip(), "limit": limit},
        )
        rows = iss_table(payload, "securities")
        result = []
        for row in rows:
            group = row.get("group")
            if group not in ALLOWED_GROUPS:
                continue
            result.append(row)
        return result

    def pick_best_match(self, query: str, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Выбирает наиболее точное совпадение: тикер/ISIN, затем торгуемые бумаги."""
        if not rows:
            return None
        needle = query.strip().upper()

        def score(row: dict[str, Any]) -> tuple:
            secid = str(row.get("secid") or "").upper()
            isin = str(row.get("isin") or "").upper()
            exact = int(secid == needle or isin == needle)
            traded = int(row.get("is_traded") or 0)
            primary = int(bool(row.get("primary_boardid")))
            return (exact, traded, primary)

        return sorted(rows, key=score, reverse=True)[0]

    async def get_instrument(self, query: str) -> Instrument:
        """Собирает полную карточку: поиск → спецификация → котировка → купоны/дивиденды."""
        query = query.strip()
        if not query:
            raise InstrumentNotFound(query)

        rows = await self.search(query)
        match = self.pick_best_match(query, rows)
        if match is None:
            # Иногда ISS лучше ищет по точному SECID без фильтра q.
            try:
                return await self._load_by_secid(query.upper())
            except (InstrumentNotFound, MoexApiError):
                raise InstrumentNotFound(query) from None

        needle = query.strip().upper()
        secid = str(match.get("secid") or "").upper()
        isin = str(match.get("isin") or "").upper()
        if needle not in {secid, isin} and len(rows) > 1:
            # Нечёткий запрос: всё равно берём лучший вариант, бот покажет карточку.
            pass
        return await self._load_by_secid(secid, search_row=match)

    async def _load_by_secid(self, secid: str, search_row: dict[str, Any] | None = None) -> Instrument:
        spec = await self._get_json(
            f"/iss/securities/{secid}.json",
            {"iss.only": "description,boards"},
        )
        description = {row["name"]: row.get("value") for row in iss_table(spec, "description")}
        if not description:
            raise InstrumentNotFound(secid)

        boards = iss_table(spec, "boards")
        group = description.get("GROUP") or (search_row or {}).get("group")
        sec_type_code = description.get("TYPE") or (search_row or {}).get("type")
        sec_type = classify_group(group, sec_type_code)
        if sec_type == "other":
            raise InstrumentNotFound(secid)

        board_row = self._pick_board(boards, search_row)
        board = (board_row or {}).get("boardid") or (search_row or {}).get("primary_boardid")
        market = (board_row or {}).get("market")
        if not market:
            market = "bonds" if sec_type == "bond" else "shares"

        market_sec, market_data = await self._load_market(secid, market, board)
        last_price, prev_price, updated = self._extract_price(market_sec, market_data, sec_type)

        face_value = _to_float(description.get("FACEVALUE") or market_sec.get("FACEVALUE"))
        quoted_in_percent = sec_type == "bond"
        price_rub = None
        if last_price is not None:
            if quoted_in_percent and face_value:
                # Котировка облигации на MOEX — процент от текущего номинала.
                price_rub = last_price / 100.0 * face_value
            else:
                price_rub = last_price

        instrument = Instrument(
            secid=str(description.get("SECID") or secid),
            isin=description.get("ISIN") or market_sec.get("ISIN"),
            shortname=str(description.get("SHORTNAME") or market_sec.get("SHORTNAME") or secid),
            name=str(description.get("NAME") or market_sec.get("SECNAME") or secid),
            sec_type=sec_type,
            board=board,
            market=market,
            currency=description.get("FACEUNIT") or market_sec.get("CURRENCYID") or "SUR",
            lot_size=_to_float(market_sec.get("LOTSIZE")),
            last_price=last_price,
            prev_price=prev_price,
            price_rub=price_rub,
            quoted_in_percent=quoted_in_percent,
            face_value=face_value,
            mat_date=_to_date(description.get("MATDATE") or market_sec.get("MATDATE")),
            coupon_percent=_to_float(description.get("COUPONPERCENT") or market_sec.get("COUPONPERCENT")),
            coupon_value=_to_float(description.get("COUPONVALUE") or market_sec.get("COUPONVALUE")),
            coupon_frequency=_to_float(description.get("COUPONFREQUENCY")),
            coupon_period=_to_float(market_sec.get("COUPONPERIOD")),
            next_coupon=_to_date(description.get("COUPONDATE") or market_sec.get("NEXTCOUPON")),
            accrued_int=_to_float(market_sec.get("ACCRUEDINT")),
            ytm=_to_float(market_data.get("YIELD") or market_sec.get("YIELDATPREVWAPRICE")),
            duration=_to_float(market_data.get("DURATION")),
            offer_date=_to_date(market_sec.get("OFFERDATE")),
            updated=updated,
        )

        if instrument.coupon_frequency is None and instrument.coupon_period:
            instrument.coupon_frequency = round(365.0 / instrument.coupon_period, 2)

        if sec_type == "bond":
            coupons, amortizations = await self.get_bondization(instrument.secid)
            instrument.coupons = coupons
            instrument.amortizations = amortizations
        elif sec_type == "share":
            dividends = await self.get_dividends(instrument.secid)
            instrument.dividends = dividends
            self._fill_dividend_stats(instrument)

        if instrument.last_price is None and instrument.price_rub is None:
            raise InstrumentNotFound(secid)
        return instrument

    def _pick_board(self, boards: list[dict[str, Any]], search_row: dict[str, Any] | None) -> dict[str, Any] | None:
        primary_id = (search_row or {}).get("primary_boardid")
        traded = [row for row in boards if int(row.get("is_traded") or 0) == 1]
        for row in traded:
            if int(row.get("is_primary") or 0) == 1:
                return row
        if primary_id:
            for row in boards:
                if row.get("boardid") == primary_id:
                    return row
        return traded[0] if traded else (boards[0] if boards else None)

    async def _load_market(
        self, secid: str, market: str, board: str | None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        paths = []
        if board:
            paths.append(f"/iss/engines/stock/markets/{market}/boards/{board}/securities/{secid}.json")
        paths.append(f"/iss/engines/stock/markets/{market}/securities/{secid}.json")
        last_error: Exception | None = None
        for path in paths:
            try:
                payload = await self._get_json(path, {"iss.only": "securities,marketdata"})
            except MoexApiError as exc:
                last_error = exc
                continue
            securities = iss_table(payload, "securities")
            marketdata = iss_table(payload, "marketdata")
            if not securities and not marketdata:
                continue
            sec_row = self._pick_market_row(securities, board)
            md_row = self._pick_market_row(marketdata, board)
            return sec_row, md_row
        if last_error:
            raise last_error
        return {}, {}

    @staticmethod
    def _pick_market_row(rows: list[dict[str, Any]], board: str | None) -> dict[str, Any]:
        if not rows:
            return {}
        if board:
            for row in rows:
                if row.get("BOARDID") == board:
                    return row
        return rows[0]

    @staticmethod
    def _extract_price(
        market_sec: dict[str, Any], market_data: dict[str, Any], sec_type: str
    ) -> tuple[float | None, float | None, str | None]:
        last = _to_float(market_data.get("LAST"))
        if last is None:
            last = _to_float(market_data.get("LCURRENTPRICE"))
        if last is None:
            last = _to_float(market_data.get("MARKETPRICE"))
        if last is None:
            last = _to_float(market_data.get("CLOSEPRICE"))
        prev = _to_float(market_sec.get("PREVPRICE") or market_sec.get("PREVLEGALCLOSEPRICE"))
        if last is None:
            last = prev
        updated = market_data.get("SYSTIME") or market_data.get("UPDATETIME") or market_sec.get("PREVDATE")
        return last, prev, str(updated) if updated else None

    async def get_bondization(self, secid: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Календарь купонов и амортизаций. Нужен для оставшихся выплат и YTM."""
        coupons = await self._fetch_bond_table(secid, "coupons")
        amortizations = await self._fetch_bond_table(secid, "amortizations")
        return coupons, amortizations

    async def _fetch_bond_table(self, secid: str, table: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        start = 0
        page = 100
        while True:
            payload = await self._get_json(
                f"/iss/securities/{secid}/bondization.json",
                {
                    "iss.only": table,
                    "start": start,
                    "limit": page,
                },
            )
            chunk = iss_table(payload, table)
            rows.extend(chunk)
            if len(chunk) < page:
                break
            start += page
            if start > 2000:
                break
        return rows

    async def get_dividends(self, secid: str) -> list[dict[str, Any]]:
        """История дивидендов. ISS может не вернуть таблицу — тогда Smart-Lab."""
        try:
            payload = await self._get_json(f"/iss/securities/{secid}/dividends.json")
            rows = iss_table(payload, "dividends")
            parsed = []
            for row in rows:
                parsed.append(
                    {
                        "secid": row.get("secid") or secid,
                        "isin": row.get("isin"),
                        "date": _to_date(row.get("registryclosedate")),
                        "value": _to_float(row.get("value")),
                        "currency": row.get("currencyid") or "RUB",
                        "source": "MOEX ISS",
                    }
                )
            parsed = [row for row in parsed if row["date"] and row["value"] is not None]
            if parsed:
                parsed.sort(key=lambda item: item["date"], reverse=True)
                return parsed
        except MoexApiError:
            pass
        return await self._dividends_from_smartlab(secid)

    async def _dividends_from_smartlab(self, secid: str) -> list[dict[str, Any]]:
        """Запасной бесплатный источник: таблица выплат на smart-lab.ru."""
        url = f"https://smart-lab.ru/q/{secid}/dividend/"
        try:
            html = await self._get_text(url)
        except MoexApiError:
            return []

        pattern = re.compile(
            r"<tr[^>]*>\s*<td>\s*"
            + re.escape(secid)
            + r"\s*</td>\s*<td>\s*(\d{2}\.\d{2}\.\d{4})\s*</td>\s*"
            r"<td>\s*(\d{2}\.\d{2}\.\d{4})\s*</td>\s*<td>.*?</td>\s*"
            r"<td>.*?<strong[^>]*>\s*([\d\s]+(?:[.,]\d+)?)\s*</strong>",
            re.IGNORECASE | re.DOTALL,
        )
        result = []
        for t_minus_1, cutoff, raw_value in pattern.findall(html):
            value = float(raw_value.replace(" ", "").replace(",", "."))
            day, month, year = cutoff.split(".")
            result.append(
                {
                    "secid": secid,
                    "isin": None,
                    "date": f"{year}-{month}-{day}",
                    "value": value,
                    "currency": "RUB",
                    "source": "Smart-Lab",
                    "t_minus_1": t_minus_1,
                }
            )
        result.sort(key=lambda item: item["date"], reverse=True)
        return result

    @staticmethod
    def _fill_dividend_stats(instrument: Instrument) -> None:
        """Дивидендная доходность ≈ сумма выплат за последние 365 дней / текущая цена."""
        if not instrument.dividends or not instrument.price_rub:
            return
        today = date.today()
        year_sum = 0.0
        last = instrument.dividends[0]
        instrument.last_dividend = last.get("value")
        instrument.last_dividend_date = last.get("date")
        for row in instrument.dividends:
            raw = row.get("date")
            value = row.get("value")
            if not raw or value is None:
                continue
            paid = datetime.strptime(raw, "%Y-%m-%d").date()
            if 0 <= (today - paid).days <= 365:
                year_sum += float(value)
        if year_sum > 0:
            instrument.dividend_yield = year_sum / instrument.price_rub * 100.0
        elif instrument.last_dividend:
            instrument.dividend_yield = float(instrument.last_dividend) / instrument.price_rub * 100.0

    async def get_quotes(self, secids: list[str]) -> dict[str, Instrument]:
        """Пакетно обновляет карточки для отчёта портфеля."""
        result: dict[str, Instrument] = {}
        for secid in secids:
            try:
                result[secid] = await self.get_instrument(secid)
            except (InstrumentNotFound, MoexApiError):
                continue
        return result
