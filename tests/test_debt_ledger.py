"""账本层与估值层用同一套债务口径（KO 2024 财年起换标签，2026-12-23）。"""
from __future__ import annotations

from ir_agent.sources import edgar_facts as EF


def _doc(**tags):
    return {"facts": {"us-gaap": {t: {"units": {"USD": [
        {"end": "2025-12-31", "val": v * 10**6, "filed": "2026-02-20", "form": "10-K"}]}}
        for t, v in tags.items()}}}


def _facts(doc):
    return {f.key: int(f.value / 10**6) for f in EF.parse_companyfacts(doc, "1231", "s") if f.period == "2025FY"}


KO = dict(LongTermDebtAndCapitalLeaseObligations=42119, LongTermDebtAndCapitalLeaseObligationsCurrent=1822,
          CommercialPaper=1495, OtherShortTermBorrowings=56)


def test_可口可乐三项债务进账本():
    f = _facts(_doc(**KO))
    assert (f["long_loan"], f["noncurrent_liab_1y"], f["short_loan"]) == (42119, 1822, 1551)


def test_同业裁剪后仍算得出():
    assert _facts(EF.slim(_doc(**KO)))["long_loan"] == 42119


def test_口径说明进notes():
    notes = []
    EF.parse_companyfacts(_doc(**KO), "1231", "s", notes=notes)
    assert any("融资租赁" in n for n in notes)


def test_利息支出认营业外利息标签():
    doc = _doc(Assets=1)
    doc["facts"]["us-gaap"]["InterestExpenseNonoperating"] = {"units": {"USD": [
        {"start": "2025-01-01", "end": "2025-12-31", "val": 338 * 10**6, "filed": "2026-02-20", "form": "10-K"}]}}
    assert _facts(doc)["interest_expense_fe"] == 338
