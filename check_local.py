"""Локальная проверка формул, базы и запросов к Мосбирже без Telegram."""

from __future__ import annotations

import asyncio
import tempfile
from datetime import date
from pathlib import Path

from calculations import (
    annual_coupon_rub,
    calculate_bond_deal,
    current_yield,
    simple_ytm,
    xirr,
)
from db import Database
from formatters import instrument_card, portfolio_card
from moex_api import InstrumentNotFound, MoexClient
from portfolio import build_report


async def check_moex() -> None:
    client = MoexClient()
    await client.start()
    try:
        share = await client.get_instrument("VTBR")
        assert share.sec_type == "share", share
        assert share.price_rub and share.price_rub > 0
        print("VTBR", share.shortname, share.price_rub, "div", share.dividend_yield)

        bond = await client.get_instrument("RU000A1086N2")
        assert bond.sec_type == "bond", bond
        assert bond.face_value and bond.price_rub
        assert bond.quoted_in_percent
        print(
            "BOND",
            bond.shortname,
            "pct",
            bond.last_price,
            "rub",
            round(bond.price_rub, 2),
            "nkd",
            bond.accrued_int,
            "ytm",
            bond.ytm,
            "coupons",
            len(bond.coupons),
        )

        fund = await client.get_instrument("TMOS")
        assert fund.sec_type == "fund", fund
        print("FUND", fund.shortname, fund.price_rub)

        try:
            await client.get_instrument("NO_SUCH_TICKER_XYZ")
            raise AssertionError("ожидали InstrumentNotFound")
        except InstrumentNotFound:
            print("NOT FOUND ok")

        card = instrument_card(bond)
        assert "облигация" in card
        print("CARD ok", len(card))
        return share, bond, fund
    finally:
        await client.close()


def check_math() -> None:
    annual = annual_coupon_rub(1000, 7.1, 35.4, 2)
    assert annual == 71.0
    cy = current_yield(71.0, 497.8)
    assert cy and abs(cy - 14.262756) < 1e-4
    ytm = simple_ytm(1000, 497.8, 71.0 * 14, 365 * 14)
    assert ytm is not None
    rate = xirr(
        [
            (date(2024, 1, 1), -1000),
            (date(2025, 1, 1), 1100),
        ]
    )
    assert rate and abs(rate - 10.0) < 0.2
    deal = calculate_bond_deal(
        face_value=1000,
        buy_price_rub=497.8,
        nkd_buy=5.25,
        quantity=10,
        commission_rub=15,
        trade_date="2026-12-28",
        maturity="2041-05-15",
        current_clean_price=497.8,
        current_nkd=5.25,
        annual_coupon=71.0,
        tax_enabled=True,
    )
    assert deal.invested > 0
    print("MATH ok", "CY", round(cy, 2), "simple YTM", round(ytm, 2), "XIRR", round(rate, 2))


async def check_db_and_portfolio(bond) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "portfolio.db")
        db.init()
        await db.ensure_user(1, "demo", "Demo")
        await db.upsert_security(bond.as_security_row())
        await db.add_transaction(
            {
                "user_id": 1,
                "tx_type": "buy",
                "ticker": bond.secid,
                "isin": bond.isin,
                "quantity": 10,
                "price": bond.price_rub,
                "commission": 10,
                "trade_date": "2026-01-15",
                "accrued": bond.accrued_int or 0,
                "status": "active",
            }
        )
        txs = await db.list_transactions(1)
        report = build_report(txs, {bond.secid: bond})
        assert report.positions
        text = portfolio_card(report)
        assert bond.secid in text
        assert report.total_value > 0
        print("PORTFOLIO ok", report.total_value, "xirr", report.xirr_pct)


async def main() -> None:
    check_math()
    share, bond, fund = await check_moex()
    await check_db_and_portfolio(bond)
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
