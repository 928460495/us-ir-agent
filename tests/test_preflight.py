"""开工前的检查：能不能建模。不联网，不调用模型。"""

from datetime import date

from ir_agent import preflight as P

AS_OF = date(2026, 6, 30)


def _dur(vals):
    return {"units": {"USD": [dict(start=f"{y}-01-01", end=f"{y}-12-31", val=v * 1e6, form="10-K", filed=f"{y + 1}-02-01")
                              for y, v in zip((2023, 2024, 2025), vals)]}}


def _inst(vals):
    return {"units": {"USD": [dict(end=f"{y}-12-31", val=v * 1e6, form="10-K", filed=f"{y + 1}-02-01")
                              for y, v in zip((2023, 2024, 2025), vals)]}}


def _doc(**drop):
    g = dict(Revenues=_dur([100, 110, 120]), CostOfRevenue=_dur([60, 66, 70]), OperatingIncomeLoss=_dur([20, 22, 25]),
             NetIncomeLoss=_dur([15, 16, 19]), DepreciationDepletionAndAmortization=_dur([5, 5, 6]),
             PaymentsToAcquirePropertyPlantAndEquipment=_dur([8, 9, 9]),
             CashAndCashEquivalentsAtCarryingValue=_inst([10, 12, 14]), PropertyPlantAndEquipmentNet=_inst([50, 54, 57]),
             Assets=_inst([100, 110, 120]), Liabilities=_inst([40, 42, 44]), StockholdersEquity=_inst([60, 68, 76]),
             AssetsCurrent=_inst([40, 45, 50]), LiabilitiesCurrent=_inst([20, 21, 22]))
    for k in drop:
        g.pop(k)
    return {"facts": {"us-gaap": g}}


SUB = {"cik": "1", "name": "测试公司", "sic": "3571", "sicDescription": "Computers", "fiscalYearEnd": "1231"}


def test_美股_普通公司可以():
    assert P.check_us("TEST", AS_OF, _doc(), SUB)["ok"] is True


def test_美股_银行按行业代码拒绝():
    r = P.check_us("TEST", AS_OF, _doc(), {**SUB, "sic": "6021", "sicDescription": "Banks"})
    assert r["ok"] is False and "银行" in r["why"]


def test_美股_缺关键科目拒绝_理由不带给程序员看的排查命令():
    r = P.check_us("TEST", AS_OF, _doc(PropertyPlantAndEquipmentNet=1), SUB)
    assert r["ok"] is False and "固定资产净额" in r["why"] and "python3" not in r["why"]


def test_美股_分析时点之后才申报的年报不算():
    assert P.check_us("TEST", date(2024, 6, 30), _doc(), SUB)["ok"] is False        # 当时只有一年


def test_取不到数据时说没查成_不当作不能(monkeypatch):
    from ir_agent.sources import edgar

    def down(*a, **k):
        raise ConnectionError("断网")

    monkeypatch.setattr(edgar, "resolve_ticker", down)
    assert P.check("TEST", AS_OF, None)["ok"] is None
