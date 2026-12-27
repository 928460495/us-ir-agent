"""营业收入、营业利润、营业成本、资本开支的取数规则。数字取自各公司年报（百万美元），结构简化。"""
import pathlib
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import income_tags as IT  # noqa: E402
import us_data as D  # noqa: E402

CONTRACT = "RevenueFromContractWithCustomerExcludingAssessedTax"
PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
YEARS = (2023, 2024, 2025)


def _dur(vals, years=YEARS, filed=None):
    return {"units": {"USD": [dict(start=f"{y}-01-01", end=f"{y}-12-31", val=v * 1e6, form="10-K",
                                   filed=filed or f"{y + 1}-02-01") for y, v in zip(years, vals) if v is not None]}}


def _inst(vals, years=(2022, 2023, 2024, 2025)):
    return {"units": {"USD": [dict(end=f"{y}-12-31", val=v * 1e6, form="10-K", filed=f"{y + 1}-02-01")
                              for y, v in zip(years, vals) if v is not None]}}


def _get(g, tag):
    return [round(x) for x in D.series(g, [tag]).values()]


def test_合同收入和总收入并存时取总收入_沃尔玛():
    g = IT.add_income({CONTRACT: _dur([642637, 674538, 706413]), "Revenues": _dur([648125, 680985, 713163])})
    assert _get(g, IT.REVENUE) == [648125, 680985, 713163]
    assert any("总收入 713,163" in n for n in IT.notes_for(g, "2025-12-31"))


def test_总收入标签比合同收入小时不用它():
    g = IT.add_income({CONTRACT: _dur([100, 110, 120]), "Revenues": _dur([30, 31, 32])})
    assert _get(g, IT.REVENUE) == [100, 110, 120]


def test_有成本合计时以对得上的那个为准():
    g = IT.add_income({CONTRACT: _dur([100, 110, 120]), "Revenues": _dur([105, 116, 150]),
                       "CostsAndExpenses": _dur([80, 90, 100]), "OperatingIncomeLoss": _dur([20, 20, 20])})
    assert _get(g, IT.REVENUE) == [100, 110, 120]


def test_重述后只报合同收入时不再沿用旧的总收入():
    a, b = _dur([100], (2024,)), _dur([90], (2024,), filed="2026-02-01")
    g = IT.add_income({CONTRACT: {"units": {"USD": a["units"]["USD"] + b["units"]["USD"]}},
                       "Revenues": _dur([104], (2024,))})
    rows = g[IT.REVENUE]["units"]["USD"]
    assert [(r["filed"], r["val"] / 1e6) for r in rows] == [("2025-02-01", 104), ("2026-02-01", 90)]


def test_不报营业利润时由税前利润倒推_礼来():
    g = IT.add_income({"Revenues": _dur([34124, 45043, 65179]), PRETAX: _dur([6554, 12680, 25731]),
                       "NonoperatingIncomeExpense": _dur([97, -219, -571])})
    assert _get(g, IT.EBIT) == [6457, 12899, 26302]


def test_分部合计冒充营业利润时换成倒推值_迪士尼():
    g = {"Revenues": _dur([91361, 94425, 102344]), "CostsAndExpenses": _dur([79447, 80593, 85847]),
         "OperatingIncomeLoss": _dur([15601, 17551, 19728]), PRETAX: _dur([7569, 12003, 14212]),
         "InterestExpense": _dur([-2070, -1812, -1906]), "InterestIncomeExpenseNonoperatingNet": _dur([-1260, -1305, -1157]),
         "IncomeLossFromEquityMethodInvestments": _dur([575, 295, 328])}
    out = IT.add_income(g)
    assert _get(out, IT.EBIT)[-1] == 15041 and "OperatingIncomeLoss" not in out
    assert _get(out, "InterestExpense") == [2070, 1812, 1906]          # 报成负数的利息翻正


def test_正常申报营业利润的公司不受影响():
    g = {"Revenues": _dur([100, 110, 120]), "CostsAndExpenses": _dur([80, 85, 90]),
         "OperatingIncomeLoss": _dur([20, 25, 30]), PRETAX: _dur([15, 20, 26]), "InterestExpense": _dur([5, 5, 4]),
         "CostOfRevenue": _dur([60, 66, 70])}
    out = IT.add_income(g)
    assert IT.EBIT not in out and IT.COST not in out and out["OperatingIncomeLoss"] is g["OperatingIncomeLoss"]


def test_不单列营业成本时由营业利润推算_一次性费用留在外面():
    g = IT.add_income({"Revenues": _dur([100, 110, 120]), "OperatingIncomeLoss": _dur([10, 12, 9]),
                       "SellingAndMarketingExpense": _dur([5, 5, 6]), "GeneralAndAdministrativeExpense": _dur([3, 3, 4]),
                       "RestructuringCharges": _dur([None, None, 8])})
    assert _get(g, IT.COST) == [82, 90, 93]                              # 120 − 9 − 10 − 8
    assert any("不单列营业成本" in n for n in IT.notes_for(g, "2025-12-31"))


def test_有毛利科目时营业成本等于营收减毛利():
    g = IT.add_income({"Revenues": _dur([100, 110, 120]), "GrossProfit": _dur([40, 44, 50])})
    assert _get(g, IT.COST) == [60, 66, 70]


def test_资本开支没有申报时按固定资产变化推算_不是0():
    g = IT.add_income({"Revenues": _dur([100, 110, 120]), "PropertyPlantAndEquipmentNet": _inst([50, 60, 75, 80]),
                       "DepreciationAndAmortization": _dur([5, 6, 7])})
    assert _get(g, IT.CAPEX) == [15, 21, 12]


def test_有申报的年份不推算():
    g = IT.add_income({"Revenues": _dur([100, 110, 120]), "PropertyPlantAndEquipmentNet": _inst([50, 60, 75, 80]),
                       "Depreciation": _dur([5, 6, 7]), "PaymentsToAcquirePropertyPlantAndEquipment": _dur([14, 20, None])})
    assert _get(g, IT.CAPEX) == [12]


def test_礼来的资本开支标签在标签链里():
    assert "PaymentsToAcquireOtherPropertyPlantAndEquipment" in D.TAGS_CF["资本开支"]


def _frames(years, missing=()):
    ends = [f"{y}-12-31" for y in years]
    inc = pd.DataFrame({k: 10.0 for k in ("营业收入", "营业成本", "经营利润", "净利润")}, index=ends)
    bal = pd.DataFrame({k: 10.0 for k in ("现金及等价物", "固定资产净额", "资产总计", "负债合计", "归母权益")}, index=ends)
    cfs = pd.DataFrame({k: 1.0 for k in ("资本开支", "折旧摊销合计")}, index=ends)
    for y in missing:
        bal.loc[f"{y}-12-31", ["资产总计", "固定资产净额"]] = float("nan")
    return inc, bal, cfs, ends


def test_刚上市缺最早一年时用剩下的两年():
    inc, bal, cfs, ends = _frames((2023, 2024, 2025), missing=(2023,))
    assert D.complete_ends(inc, bal, cfs, ends) == ["2024-12-31", "2025-12-31"]


def test_最近一年缺科目不能靠去掉年份绕过去():
    inc, bal, cfs, ends = _frames((2023, 2024, 2025), missing=(2025,))
    assert D.complete_ends(inc, bal, cfs, ends) == ends
    with pytest.raises(D.DataError, match="资产总计"):
        D.assert_complete(inc, bal, cfs, ends, {})


def test_资本开支取不到时拒绝():
    inc, bal, cfs, ends = _frames((2023, 2024, 2025))
    with pytest.raises(D.DataError, match="资本开支"):
        D.assert_complete(inc, bal, cfs.drop(columns="资本开支"), ends, {})


def test_租车公司拒绝():
    _, bal, _, ends = _frames((2024, 2025))
    g = {"PropertySubjectToOrAvailableForOperatingLeaseNet": _inst([5e-6 * 1e6], (2025,))}
    with pytest.raises(D.DataError, match="出租"):
        D._refuse_lessor(g, bal, ends)


def test_只有现金的公司固定资产按0():
    _, bal, _, _ = _frames((2024, 2025))
    diag = {}
    b = bal.drop(columns="固定资产净额")
    D._no_ppe(b, diag)
    assert (b["固定资产净额"] == 0).all() and diag["推导"]
    c = bal.drop(columns="固定资产净额"); c["现金及等价物"] = 1.0
    D._no_ppe(c, {})
    assert "固定资产净额" not in c


def test_全空的整数列不报错_嘉年华():
    cfs = pd.DataFrame({"折旧摊销合计": [None, None], "折旧": [2233, 2275], "无形摊销": [None, None]}).astype(float)
    D._derive_da(cfs, {})
    assert cfs["折旧摊销合计"].tolist() == [2233, 2275]
