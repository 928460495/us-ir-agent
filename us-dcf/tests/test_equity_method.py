"""权益法持股：上市部分按市值、其余按账面，进非经营资产、出投入资本，不重复计（KO-1223-2，2026-12-23）。不联网。"""
from __future__ import annotations

import pandas as pd
import pytest

import equity_method as EM

E = "2025-12-31"


def f(val, end=E, form="10-K", filed="2026-02-20", start=None):
    x = dict(end=end, val=val * 1e6, form=form, filed=filed)
    return {**x, "start": start} if start else x


def g(**tags):
    return {t: {"units": {"USD": v if isinstance(v, list) else [f(v)]}} for t, v in tags.items()}


def test_上市部分账面查不到_取市值与账面较大者_不相加():
    v, note = EM.value(g(EquityMethodInvestments=20235, EquityMethodInvestmentQuotedMarketValue=34286), E)
    assert v == 34286 and "未加" in note


def test_市值小于全部账面时取账面():
    v, _ = EM.value(g(EquityMethodInvestments=20235, EquityMethodInvestmentQuotedMarketValue=5000), E)
    assert v == 20235


def test_没有同日市值用账面():
    d = g(EquityMethodInvestments=20235,
          EquityMethodInvestmentQuotedMarketValue=[f(30000, end="2024-12-31", filed="2025-02-20")])
    v, note = EM.value(d, E)
    assert v == 20235 and "账面" in note


def test_没有权益法持股():
    assert EM.value(g(Assets=1), E) == (0.0, "")


def test_合成科目带申报日_市值晚披露时先是账面():
    d = g(EquityMethodInvestments=[f(20235, filed="2026-02-01")],
          EquityMethodInvestmentQuotedMarketValue=[f(34286, filed="2026-02-20")])
    rows = EM.add_value(d)[EM.TAG]["units"]["USD"]
    assert [(r["filed"], r["val"]) for r in rows] == [("2026-02-01", 20235e6), ("2026-02-20", 34286e6)]


def _bal(onca=30000.0, lti=0.0):
    return pd.DataFrame({"其他非流动资产": [onca], "长期投资": [lti]}, index=[E])


def _inc(gap):
    """gap：其他经营损益（收益为正），两年。"""
    ends = ["2024-12-31", E]
    return pd.DataFrame({"营业收入": [100.0] * 2, "营业成本": [40.0] * 2, "销售及管理费用": [30.0] * 2,
                         "经营利润": [30.0 + x for x in gap]}, index=ends)


KO = dict(EquityMethodInvestments=20235, EquityMethodInvestmentQuotedMarketValue=34286)


def test_账面从其他非流动资产移到长期投资_市值差额另加():
    bal = _bal()
    r = EM.reclass(g(**KO), bal, _inc([-5, -5]), [E])
    assert bal.loc[E, "其他非流动资产"] == 9765 and bal.loc[E, "长期投资"] == 20235
    assert r["uplift"] == 34286 - 20235


def test_长期投资标签已含权益法时不重复移():
    bal = _bal(lti=25000.0)
    r = EM.reclass(g(**KO, LongTermInvestments=25000), bal, _inc([-5, -5]), [E])
    assert bal.loc[E, "长期投资"] == 25000 and bal.loc[E, "其他非流动资产"] == 30000 and r["uplift"] == 14051


def test_权益法收益已在经营利润里_不再加回():
    d = g(**KO, IncomeLossFromEquityMethodInvestments=[
        f(8, end="2024-12-31", start="2024-01-01"), f(9, start="2025-01-01")])
    bal = _bal()
    r = EM.reclass(d, bal, _inc([8, 9]), ["2024-12-31", E])
    assert bal.loc[E, "长期投资"] == 0 and r["uplift"] == 0 and "经营利润" in r["note"]


def test_估值层报表用上_恒等式不变(monkeypatch):
    import us_calibrate as C
    assert C.nonop_assets({"lti": 20235.0}, {"equity_method": {"uplift": 14051.0}}) == 34286.0
    assert C.nonop_assets({"lti": 80213.0}, {}) == 80213.0
