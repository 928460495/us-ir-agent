"""有息负债按组取数（KO 2024 财年起换标签，2026-12-23 复查）。不联网；数字取自各公司 10-K（百万美元）。"""
from __future__ import annotations

import pytest

import debt_tags as DT
import us_data as D

E = "2025-12-31"


def _g(filed="2026-02-20", form="10-K", end=E, **tags):
    return {t: {"units": {"USD": [{"end": end, "val": v * 1_000_000, "filed": filed, "form": form}]}}
            for t, v in tags.items()}


def _got(g, end=E):
    """(长期, 一年内到期, 短期) 最新版本，百万；没有给 None。"""
    out = DT.add_debt(g)
    def last(tag):
        rows = [r for r in out.get(tag, {}).get("units", {}).get("USD", []) if r["end"] == end]
        return max(rows, key=lambda r: r["filed"])["val"] / 1e6 if rows else None
    return tuple(last(t) for t in (DT.LONG, DT.CURRENT, DT.SHORT))


def test_非流动加一年内到期():
    assert _got(_g(LongTermDebtNoncurrent=68208, LongTermDebtCurrent=9906, LongTermDebt=78114,
                   CommercialPaper=1997)) == (68208, 9906, 1997)


def test_可口可乐_债务与融资租赁合并列报的标签():
    g = _g(LongTermDebtAndCapitalLeaseObligations=42119, LongTermDebtAndCapitalLeaseObligationsCurrent=1822,
           CommercialPaper=1495, OtherShortTermBorrowings=56)
    assert _got(g) == (42119, 1822, 1551)                   # 主表「短期借款及票据」1,551 = 1,495 + 56
    assert any("融资租赁" in n for n in DT.notes_for(g, E))


def test_只有合计_按定义减去一年内到期():
    assert _got(_g(LongTermDebt=8468, LongTermDebtCurrent=999)) == (7469, 999, None)


def test_合计标签装的是非流动部分时不减_用账面本金核对():
    # 特斯拉 2025：6,584 + 1,569 = 8,153，本金 8,177；减了会少算 15.7 亿
    g = _g(LongTermDebt=6584, LongTermDebtCurrent=1569, DebtInstrumentCarryingAmount=8177)
    assert _got(g) == (6584, 1569, None)
    assert any("非流动" in n for n in DT.notes_for(g, E))
    # Adobe 2024：4,129 + 1,499 = 5,628，本金 5,650
    assert _got(_g(LongTermDebt=4129, DebtCurrent=1499, LongTermDebtCurrent=1500,
                   DebtInstrumentCarryingAmount=5650))[:2] == (4129, 1499)


def test_合计对得上本金时照减():
    assert _got(_g(LongTermDebt=78114, LongTermDebtCurrent=9906, DebtInstrumentCarryingAmount=78678)
                )[:2] == (68208, 9906)


def test_只有合计且推不出一年内到期_全放长期():
    assert _got(_g(LongTermDebt=6210)) == (6210, None, None)


def test_DebtCurrent已含短期借款_不重复加():
    # 惠普企业：DebtCurrent 4,609 = 一年内到期 3,796 + 其余 813；ShortTermBorrowings 也报 4,609
    assert _got(_g(LongTermDebtNoncurrent=17756, DebtCurrent=4609, LongTermDebtCurrent=3796,
                   ShortTermBorrowings=4609)) == (17756, 3796, 813)
    # 恩智浦：商业票据标签 2,000 大于 DebtCurrent 1,250（额度而非余额），以 DebtCurrent 为准
    assert sum(_got(_g(LongTermDebtNoncurrent=10000, DebtCurrent=1250, LongTermDebtCurrent=1250,
                       CommercialPaper=2000))[1:]) == 1250


def test_只有DebtCurrent时全记一年内到期():
    assert _got(_g(LongTermDebtNoncurrent=100, DebtCurrent=30)) == (100, 30, None)
    assert _got(_g(LongTermDebtNoncurrent=100, DebtCurrent=30, CommercialPaper=10)) == (100, 20, 10)


def test_只有分项长期债务_取最大一个不相加_并说明():
    g = _g(ConvertibleDebtNoncurrent=400, LongTermNotesPayable=900)
    assert _got(g)[0] == 900
    assert any("LongTermNotesPayable" in n for n in DT.notes_for(g, E))


def test_为零的标签不挡住后面有数的标签():
    assert _got(_g(LongTermDebtNoncurrent=0, LongTermDebtAndCapitalLeaseObligations=50))[0] == 50
    assert _got(_g(LongTermDebtNoncurrent=0))[0] == 0


def test_没有债务标签时原样返回():
    g = _g(Assets=1)
    assert DT.add_debt(g) is g


def test_申报日取所用标签全部披露那天_后来的修订另记一版():
    g = _g(LongTermDebt=100)
    g["LongTermDebtCurrent"] = {"units": {"USD": [
        {"end": E, "val": 30e6, "filed": "2026-05-01", "form": "10-Q"}]}}
    rows = DT.add_debt(g)[DT.LONG]["units"]["USD"]
    assert [(r["filed"], r["val"] / 1e6, r["form"]) for r in rows] == [
        ("2026-02-20", 100, "10-K"), ("2026-05-01", 70, "10-K")]


def test_估值层三个科目都用这一份():
    g = DT.add_debt(_g(LongTermDebtAndCapitalLeaseObligations=42119,
                       LongTermDebtAndCapitalLeaseObligationsCurrent=1822, CommercialPaper=1495))
    for name, want in (("长期债务", 42119), ("一年内到期债务", 1822), ("短期借款", 1495)):
        assert D.pick_series(g, D.TAGS_BS[name], [E], False, D.MN, None, {"缺失": []}, name) == [
            pytest.approx(want)]
