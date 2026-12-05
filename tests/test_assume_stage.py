"""判断项环节（full._propose_assumptions / _stop_for_assume_review）接统一审核循环（spec 5.6a）。不调模型。"""
from __future__ import annotations

import json
from datetime import date

from judge_stub import Judge

LABELS = ["2026E"]
ROWS = ("假设: 营收增速 | 第1年 | -2% | 3% | 8% | 无数据（估计），参照行业\n"
        "假设: 毛利率 | 第1年 | -1% | 0% | 1% | 无数据（估计），参照同业")


class _R:
    from ir_agent.ledger import FactLedger
    ledger = FactLedger()
    period = "2025FY"


class _Client:
    """撰写者与审核者共用一个客户端（`_propose_assumptions` 就是这样传的）：按提示词分流。"""

    def __init__(self, judge):
        self.judge, self.writer_prompts = judge, []

    def __call__(self, prompt):
        if "必须逐条作答的条目" in prompt:
            return self.judge(prompt)
        if "SELF_EDIT" in prompt or "亲自修改" in prompt or "第二审核者" in prompt:
            return ""
        self.writer_prompts.append(prompt)
        if "当前稿（已编句号）" in prompt:
            return "改 S1: " + ROWS.splitlines()[0]
        return ROWS


def _setup(monkeypatch):
    from ir_agent import dcf
    monkeypatch.setattr(
        dcf, "calibrate_only",
        lambda code, as_of, ledger: {"judg": {"g_stats": (), "gm_stats": ()},
                                     "periods": {"proj": LABELS}})


def _propose(tmp_path, client):
    from ir_agent import full
    arts: dict = {}
    msg = full._propose_assumptions("600584", _R(), "body", {}, date(2026, 9, 7),
                                    tmp_path, client, arts)
    return msg, arts


def test_争议当场停_消息带争议记录与可续跑的底稿_落盘记录与loop(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    judge = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
    msg, arts = _propose(tmp_path, _Client(judge))
    rec = tmp_path / "争议记录_DCF判断项.md"
    assert rec.exists() and "[后果] 营收路径" in rec.read_text(encoding="utf-8")
    assert str(rec) in msg and "争议" in msg
    assert str(tmp_path / full.ASSUMPTIONS_FAILED_JSON) in msg
    assert str(tmp_path / full.ASSUMPTIONS_JSON) in msg and "--value" in msg
    loop = json.loads((tmp_path / "assumptions_loop.json").read_text(encoding="utf-8"))
    assert loop["escalated"] and [d["item"] for d in loop["disputes"]] == ["营收路径"]
    assert (tmp_path / full.ASSUMPTIONS_ROUNDS_MD).read_text(encoding="utf-8").count("## 第 ") == 3
    assert (tmp_path / full.ASSUMPTIONS_FAILED_JSON).exists()
    # 没通过审核的稿子不能冒充门③ 批准的对象，也不留审核通过的指纹
    assert not (tmp_path / full.ASSUMPTIONS_JSON).exists()
    assert not (tmp_path / full.ASSUMPTIONS_REVIEW_JSON).exists()
    assert full.ASSUMPTIONS_ART not in arts


def test_争议后按消息操作可续跑_底稿存成assumptions_json读回得到判断项(tmp_path, monkeypatch):
    """人工续跑路径（`research.next_actions` 与停下消息同一套）：以 assumptions_failed.json 为底稿
    改好存为 assumptions.json，再跑 --value 签名即为确认。这里走到读回那一步。"""
    import shutil

    from ir_agent import assume, full
    _setup(monkeypatch)
    judge = Judge({("后果", "营收路径"): "致命"}, sentences={("后果", "营收路径"): (1,)})
    client = _Client(judge)
    msg, _ = _propose(tmp_path, client)
    n_calls = len(client.writer_prompts)
    shutil.copy(tmp_path / full.ASSUMPTIONS_FAILED_JSON, tmp_path / full.ASSUMPTIONS_JSON)
    a, edits = assume.from_json(json.loads(
        (tmp_path / full.ASSUMPTIONS_JSON).read_text(encoding="utf-8")), code="600584")
    assert len(a.rows) == 2 and a.labels == LABELS and edits == []
    assert len(client.writer_prompts) == n_calls, "读回不调模型"


def test_停下消息由本次的disputed标记决定_不看磁盘上有没有旧争议记录(tmp_path):
    from ir_agent import assume_review as AR
    from ir_agent import full
    (tmp_path / "争议记录_DCF判断项.md").write_text("旧的", encoding="utf-8")
    e = AR.ReviewStop("判断项审核未完成：审核者补答 2 次仍不全（x）",
                      [AR.Round(1, "原文")], last=None)
    msg = full._stop_for_assume_review(tmp_path, {}, e, code="600584")
    assert "争议记录" not in msg and "审核未完成" in msg
    assert (tmp_path / full.FAILED_RAW).read_text(encoding="utf-8") == "原文"


def test_审核者答不全_停下_LoopRound的各轮记录与最后一稿能落盘(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    judge = Judge(skip={("后果", "营收路径")})
    msg, _ = _propose(tmp_path, _Client(judge))
    assert "审核未完成" in msg and "争议记录" not in msg
    assert "审核者原文" in (tmp_path / full.ASSUMPTIONS_ROUNDS_MD).read_text(encoding="utf-8")
    assert (tmp_path / full.FAILED_RAW).read_text(encoding="utf-8").startswith("假设: 营收增速")
    assert (tmp_path / full.ASSUMPTIONS_FAILED_JSON).exists()
    assert not list(tmp_path.glob("争议记录_*.md"))


def test_通过时照旧落盘_另写assumptions_loop_json(tmp_path, monkeypatch):
    from ir_agent import full
    _setup(monkeypatch)
    _propose(tmp_path, _Client(Judge()))
    assert (tmp_path / full.ASSUMPTIONS_JSON).exists()
    assert (tmp_path / full.ASSUMPTIONS_REVIEW_JSON).exists()
    loop = json.loads((tmp_path / "assumptions_loop.json").read_text(encoding="utf-8"))
    assert loop["escalated"] is False and len(loop["rounds"]) == 1
    assert not list(tmp_path.glob("争议记录_*.md"))
