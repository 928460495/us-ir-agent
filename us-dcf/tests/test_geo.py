"""收入地域加权 ERP 的来源顺序：SEC → FMP（过同一套规则）→ 纯美国 + 说明。选取规则见 test_geo_select。不联网。"""
import datetime as dt
import json
from pathlib import Path

import pytest

import us_data as D

FX = Path(__file__).parent / "fixtures"
CO = json.loads((FX / "geo_members.json").read_text(encoding="utf-8"))
CRP = json.loads((FX / "crp_2026.json").read_text(encoding="utf-8"))
AS = dt.date(2026, 12, 21)


@pytest.fixture(autouse=True)
def _crp(monkeypatch):
    monkeypatch.setenv("FMP_API_KEY", "K")
    monkeypatch.setattr(D, "country_risk_premiums", lambda: dict(CRP, source="test"))
    monkeypatch.setattr(D, "_json", lambda *a, **k: [])


def _sec(t):
    c = CO[t]
    return dict(tables={"geo": c["geo"], "segment": c["segment"]}, totals=c["totals"], fy=c["period"], filed=c["filed"])


def _fmp(monkeypatch, t, date=None):
    monkeypatch.setattr(D, "_json", lambda *a, **k: [dict(fiscalYear=2025, date=date or CO[t]["fmp_date"], data=CO[t]["fmp"])])


def _rev(t):
    return {CO[t]["fmp_date"]: CO[t]["totals"][0] / 1e6}


def test_SEC能用就用SEC_写明申报日():
    g = D.geo_weighted_erp("CAT", 0.0397, sec=_sec("CAT"), as_of=AS)
    assert g["ok"] and g["status"] == "live" and g["erp"] == pytest.approx(0.0472, abs=2e-4)
    assert "SEC" in g["source"] and "2026-02-13" in g["source"]


def test_SEC选不出_退FMP(monkeypatch):
    _fmp(monkeypatch, "XOM")
    g = D.geo_weighted_erp("XOM", 0.0397, sec=_sec("XOM"), revenue=_rev("XOM"), as_of=AS)
    assert g["status"] == "backup" and g["erp"] == pytest.approx(0.0487, abs=2e-4) and "SEC" in g["why"]


@pytest.mark.parametrize("t,rev,say", [("KO", True, "覆盖不到"), ("KO", False, "没有同一财年的总营收可核对")])
def test_FMP覆盖不足或无从核对_退纯美国并说清(monkeypatch, t, rev, say):
    _fmp(monkeypatch, t)
    g = D.geo_weighted_erp(t, 0.0397, revenue=_rev(t) if rev else {}, as_of=AS)
    assert not g["ok"] and g["erp"] == 0.0397 and say in g["note"] and "退回纯美国 ERP" in g["note"]


def test_FMP财年截止日晚于时点的不用(monkeypatch):
    _fmp(monkeypatch, "NVDA")
    assert D.revenue_geography("NVDA", dt.date(2026, 1, 1)) == [] and D.revenue_geography("NVDA", AS)


def test_没有key时说清(monkeypatch):
    monkeypatch.delenv("FMP_API_KEY")
    assert "没有设置 FMP_API_KEY" in D.geo_weighted_erp("X", 0.04, as_of=AS)["note"]


def test_ERP等于行内权重乘CRP之和_与工作簿公式同精度():
    g = D.geo_weighted_erp("ORCL", 0.0397, sec=_sec("ORCL"), as_of=AS)
    assert g["erp"] == pytest.approx(g["base"] + sum(round(r["weight"], 4) * r["crp"] for r in g["rows"]), abs=2e-5)


# ── 代码审查 2026-12-22：说清是哪一步、为什么 ──
def _boom(e):
    return lambda *a, **k: (_ for _ in ()).throw(e)


def test_两个来源都出错时_说的是出错而不是没有(monkeypatch):
    monkeypatch.setattr(D, "_json", _boom(TimeoutError("https://x?apikey=K")))
    g = D.geo_weighted_erp("X", 0.04, sec=dict(why="SEC 年报取数出错（ConnectionError）"), as_of=AS)
    assert "SEC 年报取数出错（ConnectionError）" in g["note"] and "FMP 取数出错（TimeoutError）" in g["note"] and "apikey" not in g["note"]


def test_FMP免费档不覆盖单独说(monkeypatch):
    monkeypatch.setattr(D, "_json", _boom(D.urllib.error.HTTPError("https://x", 402, "x", {}, None)))
    assert "FMP 免费档不覆盖" in D.geo_weighted_erp("X", 0.04, as_of=AS)["note"]


def test_最新财年还没申报时_用上一年的地区收入(monkeypatch):
    """财年已结束、年报未申报：账本里只有上一年的总营收，FMP 却已有新一年的行。"""
    c = CO["XOM"]
    old = str(int(c["fmp_date"][:4]) - 1) + c["fmp_date"][4:]
    monkeypatch.setattr(D, "_json", lambda *a, **k: [dict(fiscalYear=2026, date=c["fmp_date"], data={"US": 1.0}),
                                                     dict(fiscalYear=2025, date=old, data=c["fmp"])])
    g = D.geo_weighted_erp("XOM", 0.0397, revenue={old: c["totals"][0] / 1e6}, as_of=AS)
    assert g["ok"] and "FY2025" in g["source"]


def test_FMP没有对应年份总营收时单独说(monkeypatch):
    _fmp(monkeypatch, "XOM")
    assert "没有同一财年的总营收可核对" in D.geo_weighted_erp("XOM", 0.0397, revenue={}, as_of=AS)["note"]
