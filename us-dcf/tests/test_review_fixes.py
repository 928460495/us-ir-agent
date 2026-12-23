"""独立检查（2026-12-24）查出的几处：当年还清债务、软件研发标签口径、权益法收益在不在经营利润里、命令行放行。不联网。"""
from __future__ import annotations

import pandas as pd
import pytest

import debt_tags as DT
import equity_method as EM
import input_checks as IC
import us_data as D

ENDS = ["2024-12-31", "2025-12-31"]


def _flow(end, val):
    return dict(start=f"{end[:4]}-01-01", end=end, val=val * 1e6, form="10-K", filed=f"{int(end[:4]) + 1}-02-20")


def _g(**tags):
    return {t: {"units": {"USD": [_flow(e, x) for e, x in zip(ENDS, v)]}} for t, v in tags.items()}


def _pt(debt, interest, reported=True):
    return dict(ltd=debt, oncl=100, assets=3500, debt=debt, interest=interest, reported=reported)


def test_当年还清债务_利率正常就放行():
    assert IC.check({ENDS[0]: _pt(1000, 50), ENDS[1]: _pt(0, 45)}) == []


def test_债务为零的其他情形照样拒绝():
    assert IC.check({ENDS[0]: _pt(0, 50), ENDS[1]: _pt(0, 45)})
    assert IC.check({ENDS[0]: _pt(1000, 50), ENDS[1]: _pt(0, 45, reported=False)})   # 没取到，不是申报为 0
    assert IC.check({ENDS[0]: _pt(100, 50), ENDS[1]: _pt(0, 45)})                    # 利率高得不合理


STD, SOFT = "ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost"


def test_标准研发标签在用时_软件标签不参与():
    ends = [f"{y}-12-31" for y in range(2021, 2026)]
    g = {STD: {"units": {"USD": [_flow(e, v) for e, v in zip(ends[1:], (900, 950, 1000, 1100))]}},
         SOFT: {"units": {"USD": [_flow(e, v) for e, v in zip(ends, (100, 101, 102, 103, 104))]}}}
    got = D.pick_series(D.rd_tags.prefer_standard(g), D.TAGS_IS["研发费用"], ends, True, 1e6, [], {"缺失": []}, "研发费用")
    assert got == [100, 900, 950, 1000, 1100]
    only = {SOFT: g[SOFT]}
    assert D.rd_tags.prefer_standard(only) is only


BASE = dict(EquityMethodInvestments=[2600, 2700], IncomeLossFromEquityMethodInvestments=[150, 160],
            Revenues=[10000, 10000], CostOfRevenue=[4000, 4000], SellingGeneralAndAdministrativeExpense=[2000, 2000],
            InterestExpense=[300, 300], InvestmentIncomeInterest=[50, 50], OtherNonoperatingIncomeExpense=[10, 10])
PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"


def _with_bal(g):
    for x in g["EquityMethodInvestments"]["units"]["USD"]:
        x.pop("start")
    return g


def _reclass(g):
    bal = pd.DataFrame({"其他非流动资产": [9000.0] * 2, "长期投资": [0.0] * 2}, index=ENDS)
    return EM.reclass(g, bal, ENDS)


def test_权益法收益与重组同在经营利润里_用税前利润认出来():
    op = [6000 - 2000 - 400 + 150, 6000 - 2000 - 400 + 160]
    g = _with_bal(_g(**BASE, OperatingIncomeLoss=op, **{PRETAX: [x - 240 for x in op]}))
    assert _reclass(g)["uplift"] == 0 and "经营利润" in _reclass(g)["note"]
    # 账本层同一判断：可比的 EV 也不减。2024 年报那天只有一年证据，还认不出
    rows = EM.add_value(g)[EM.TAG]["units"]["USD"]
    assert [r["end"] for r in rows] == [ENDS[0]]


def test_可口可乐_税前利润证明不在经营利润里():
    g = _with_bal(_g(**{**BASE, "IncomeLossFromEquityMethodInvestments": [1770, 2031], "InterestExpense": [1656, 1654],
                        "InvestmentIncomeInterest": [988, 786], "OtherNonoperatingIncomeExpense": [1992, 1073]},
                     OperatingIncomeLoss=[9992, 13762], **{PRETAX: [13086, 15998]}))
    assert EM.in_ebit(g) is False and EM.TAG in EM.add_value(g)


def test_核对不出时写明():
    g = _with_bal(_g(**BASE, OperatingIncomeLoss=[3000, 3000]))
    assert EM.in_ebit(g) is None and "核对不出" in _reclass(g)["note"]


def test_流动债务合计可能含商业票据时写明():
    _, _, notes = DT.choose({"LongTermDebt": 50000, "DebtCurrent": 10000})
    assert any("可能偏低" in n for n in notes)
    assert not any("可能偏低" in n for n in DT.choose({"LongTermDebt": 50000, "DebtCurrent": 10000, "CommercialPaper": 8000})[2])


def test_命令行遇到输入疑点不出值(monkeypatch, capsys):
    import us_calibrate, us_dcf
    monkeypatch.setattr(us_calibrate, "calibrate", lambda *a, **k: {"input_problems": ["有息负债为 0"]})
    monkeypatch.setattr("sys.argv", ["us_dcf.py", "XYZ"])
    assert us_dcf.main() == 3 and "有息负债为 0" in capsys.readouterr().err
