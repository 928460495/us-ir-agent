"""方法论预研阶段（full._research_methodology）接统一审核循环（spec 5.6a）。不调模型。"""
from __future__ import annotations

import json

import pytest

from judge_stub import Judge

DSL = """模式: 水平
因子: 量 | 出货量 | 万吨 | 年报 | 出货量
因子: 价 | 单价 | 元 | 年报 | 单价
因子: 本 | 单位成本 | 元 | 年报 | 单位成本
公式: 营收 = 量 × 价
公式: 毛利率 = (价 − 本) ÷ 价
"""


class _Writer:
    def __init__(self, *outs):
        self.outs, self.prompts = list(outs), []

    def __call__(self, p):
        self.prompts.append(p)
        return self.outs[min(len(self.prompts), len(self.outs)) - 1]


class _R:
    code = "600584"


def _setup(monkeypatch):
    import ir_agent.sources.taxonomy as tax
    from ir_agent.sources.taxonomy import Entry
    monkeypatch.setattr(tax, "fetch_all", lambda: [
        Entry(code="600584", name="长电科技", path="电子-半导体-封测")])


def test_有争议时当场停下_消息带争议记录路径_落盘三份记录(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    w = _Writer(DSL, "改 S1: 模式: 水平", "改 S1: 模式: 水平")
    j = Judge({"模式": "致命"}, sentences={"模式": (1,)})
    with pytest.raises(full.MethodologyStop) as e:
        full._research_methodology("600584", _R(), tmp_path, w, judge=j)
    rec = tmp_path / "争议记录_驱动因子分解.md"
    assert str(rec) in str(e.value) and rec.exists()
    assert "[模式] 模式" in rec.read_text(encoding="utf-8")
    loop = json.loads((tmp_path / "drivers_loop.json").read_text(encoding="utf-8"))
    assert loop["escalated"] and [d["item"] for d in loop["disputes"]] == ["模式"]
    assert (tmp_path / full.DRIVERS_ROUNDS_MD).read_text(encoding="utf-8").count("## 第 ") == 3
    assert not (tmp_path / full.DRIVERS_MD).exists(), "有争议不写 drivers.md，免得重跑时被当成人已确认"
    assert (tmp_path / full.DRIVERS_FAILED_RAW).exists(), "最后一稿落盘，供人改"


def test_无争议时照旧落盘_另写drivers_loop_json(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    m, note = full._research_methodology("600584", _R(), tmp_path, _Writer(DSL), judge=Judge())
    assert m is not None and (tmp_path / full.DRIVERS_MD).exists()
    assert (tmp_path / full.DRIVERS_REVIEW_JSON).exists()
    loop = json.loads((tmp_path / "drivers_loop.json").read_text(encoding="utf-8"))
    assert loop["escalated"] is False and len(loop["rounds"]) == 1
    assert not list(tmp_path.glob("争议记录_*.md"))


def test_审核者答不全_停下_各轮记录能渲染循环轮次(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    with pytest.raises(full.MethodologyStop, match="审核未完成"):
        full._research_methodology("600584", _R(), tmp_path, _Writer(DSL),
                                   judge=Judge(skip={("模式", "模式")}))
    assert "审核者原文" in (tmp_path / full.DRIVERS_ROUNDS_MD).read_text(encoding="utf-8")
    assert (tmp_path / full.DRIVERS_FAILED_RAW).read_text(encoding="utf-8").startswith("模式")
