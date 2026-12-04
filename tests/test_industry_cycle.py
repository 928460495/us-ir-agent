"""行业周期判断有据可依（spec 2026-12-04-industry-cycle-design）。不联网。

TSLA-1204：汽车（FF49-23）一条行业官方统计都没有；NVDA-1203b：行业周期的话被辩论判无据。
根因是登记表只有四个行业，且宏观定性模块从未见过行业数据。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal as D

from ir_agent.sources import fred
from ir_agent.sources.snapshot import SnapshotStore

AS_OF = date(2026, 10, 26)
AGENCIES = ("劳工统计局", "人口普查局", "美联储", "经济分析局", "能源信息署", "交通统计局",
            "地产经纪商协会", "标普")


# ── Task 1：映射表 ────────────────────────────────────────────

def test_49个行业都有登记或写明原因():
    for n in range(1, 50):
        assert bool(fred.industry_series(n)) != (n in fred.NO_INDUSTRY_STATS), n
    assert set(fred.NO_INDUSTRY_STATS) == {48, 49}
    assert all(len(why) > 8 for why in fred.NO_INDUSTRY_STATS.values())


def test_标签非空且写明发布机构():
    keys = {s.key for v in fred.US_INDUSTRY.values() for s in v}
    assert len(keys) > 60
    for k in keys:
        assert k.startswith("macro.ind_")
        label = fred.IND_LABELS[k]
        assert any(a in label for a in AGENCIES), label


def test_四个现有行业序列与键不变():
    got = {n: [(s.key, s.series_id) for s in fred.industry_series(n)] for n in (21, 35, 37, 43)}
    assert got == {
        35: [("macro.ind_computer_shipments_yoy", "A34SVS"), ("macro.ind_computer_production_yoy", "IPG334S")],
        37: [("macro.ind_semiconductor_production_yoy", "IPG3344S"),
             ("macro.ind_computer_shipments_yoy", "A34SVS")],
        21: [("macro.ind_machinery_shipments_yoy", "A33SVS"), ("macro.ind_machinery_production_yoy", "IPG333S")],
        43: [("macro.ind_retail_sales_yoy", "RSXFS"), ("macro.ind_general_merchandise_sales_yoy", "RSGMS")],
    }


def test_汽车三条序列_库存销售比取原值():
    specs = {s.series_id: s for s in fred.industry_series(23)}
    assert set(specs) == {"TOTALSA", "IPG3361T3S", "AISRSA"}
    assert specs["AISRSA"].transform == "level" and specs["AISRSA"].unit == "x"
    assert not specs["AISRSA"].key.endswith("_yoy")


def test_WTI用月度序列():
    assert {s.series_id for s in fred.industry_series(30)} == {"IPG211S", "MCOILWTICO"}
    assert all(s.freq == "M" for s in fred.industry_series(30))


def test_同一序列按行业给不同的端():
    side = lambda n: {s.series_id: e for s, e in fred.industry_rows(n)}        # noqa: E731
    assert side(18)["HOUST"] == "需求" and side(47)["HOUST"] == "供给"
    assert [s for s, _ in fred.industry_rows(23)] == list(fred.industry_series(23))


def _fake_obs(monkeypatch, rows):
    end = fred._realtime_end(AS_OF)
    obs = [{"date": d, "value": v, "realtime_start": "2026-10-01", "realtime_end": end} for d, v in rows]
    monkeypatch.setattr(fred, "_observations", lambda sid, as_of, store: (obs, "fred_x"))


def test_库存销售比按原值入账(monkeypatch, tmp_path):
    _fake_obs(monkeypatch, [("2026-08-01", "2.5")])
    fs = fred.fetch_series_asof("AISRSA", AS_OF, SnapshotStore(tmp_path))
    f = [f for f in fs if f.key.startswith("macro.ind_")][0]
    assert f.value == D("2.5") and f.unit == "x" and f.period == "2026-08"


def test_拖欠率为季度百分数(monkeypatch, tmp_path):
    _fake_obs(monkeypatch, [("2026-04-01", "1.5")])
    fs = fred.fetch_series_asof("DRALACBS", AS_OF, SnapshotStore(tmp_path))
    assert [(f.value, f.period) for f in fs] == [(D("0.015"), "2026Q2S")]


def test_季度序列同季同比(monkeypatch, tmp_path):
    _fake_obs(monkeypatch, [("2025-04-01", "100"), ("2026-04-01", "104")])
    fs = fred.fetch_series_asof("FDEFX", AS_OF, SnapshotStore(tmp_path))
    assert [(f.value, f.period) for f in fs] == [(D("0.04"), "2026Q2S")]
