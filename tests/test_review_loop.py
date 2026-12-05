"""统一审核循环（spec 5.3、5.6a）。"""
import json

import pytest

from ir_agent import assume_review as AR
from ir_agent import numcheck, review_loop as RL
from ir_agent import sentences as S
from ir_agent.methodology_review import Verdict
from tests.judge_stub import Judge

SOURCE = "出货 77 万台"


@pytest.fixture(autouse=True)
def _no_escalation(monkeypatch):
    """escalation.py 属 Task 7；未升级的测试不应走到这里。"""
    monkeypatch.setattr(RL, "_escalate",
                        lambda judge, judge2, st, rounds, draft, fatal: (draft, []))


class Writer:
    def __init__(self, outs):
        self.outs = list(outs)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        return self.outs[min(len(self.prompts), len(self.outs)) - 1]


def _read(raw):
    if "坏" in raw:
        raise RL.Unreadable("稿子里有「坏」字")
    return raw


def _code(draft, view):
    out = []
    for k, s in enumerate(S.split(draft), 1):
        for i in numcheck.check(s.text, [SOURCE], sentence_id=k):
            out.append(Verdict("代码", "数字核对", "致命", i.detail + "。",
                               sentences=(k,), origin="code"))
    return out


def stage():
    return RL.Stage(name="测试", prompt="请写稿。", read=_read, facts=lambda v: [],
                    checklist=lambda v: [("论点", "甲")], code_issues=_code,
                    rules="审核规则。", kinds=("论点",), materials="资料：出货 77 万台")


def run_stage(w, j, rounds=3, **kw):
    return RL.run(w, j, stage(), max_rounds=rounds, **kw)


def test_第一轮无致命即通过():
    res = run_stage(Writer(["甲。出货 77 万台。"]), Judge({}))
    assert len(res.rounds) == 1
    assert res.disputes == [] and res.escalated is False
    assert res.draft == "甲。出货 77 万台。"
    assert res.review.fatal() == []


def test_数字找不到成为代码致命_带句号():
    res = run_stage(Writer(["出货 78 万台。", "改 S1: 出货 77 万台。"]), Judge({}))
    r1 = res.rounds[0]
    assert r1.code[0].sentences == (1,)
    assert r1.code[0].origin == "code" and r1.code[0].level == "致命"
    assert len(res.rounds) == 2 and res.draft == "出货 77 万台。"


def test_第二轮只应用补丁_未点名句不变():
    res = run_stage(Writer(["甲。出货 78 万台。", "改 S2: 出货 77 万台。"]), Judge({}))
    assert res.draft == "甲。出货 77 万台。"
    assert res.rounds[1].patches[0].op == "改"
    assert res.rounds[1].rejected == []


def test_改未点名句子_记为补丁格式致命_稿子不变():
    w = Writer(["甲。出货 78 万台。", "改 S1: 乙。\n改 S2: 出货 77 万台。"])
    res = run_stage(w, Judge({}), rounds=2)
    r2 = res.rounds[1]
    assert r2.draft == "甲。出货 77 万台。"
    assert r2.rejected
    assert any(v.subject == "补丁格式" and v.origin == "code" and v.level == "致命"
               for v in r2.code)
    assert res.review.fatal()


def test_第二轮输出全稿而非补丁_不应用_记格式问题():
    w = Writer(["甲。出货 78 万台。", "甲。出货 77 万台。"])
    res = run_stage(w, Judge({}), rounds=2)
    r2 = res.rounds[1]
    assert r2.draft == "甲。出货 78 万台。"
    assert any(v.subject == "补丁格式" and v.origin == "code" for v in r2.code)


def test_读不出来_不调审核者_下一轮允许全稿():
    w = Writer(["坏稿", "好稿。"])
    j = Judge({})
    res = run_stage(w, j)
    r1 = res.rounds[0]
    assert r1.review is None and r1.code[0].why.startswith("无法读数：")
    assert r1.code[0].level == "致命"
    assert len(j.prompts) == 1          # 只有第 2 轮调了审核者
    assert "本轮请输出**全稿**" in w.prompts[1]
    assert res.draft == "好稿。" and len(res.rounds) == 2


def test_审核者第二轮看到改前改后与上一轮结论():
    j = Judge({"论点": "致命"}, {}, sentences={"论点": (2,)})
    w = Writer(["甲。出货 78 万台。", "改 S2: 出货 77 万台。"])
    res = run_stage(w, j)
    assert len(res.rounds) == 2
    assert "这是第 2 轮" not in j.prompts[0]
    p2 = j.prompts[1]
    assert "这是第 2 轮" in p2
    assert "[论点] 甲：致命" in p2
    assert "改前：出货 78 万台。" in p2 and "改后：出货 77 万台。" in p2
    assert "[S2] 出货 77 万台。" in p2
    assert "[S1] 甲。" in w.prompts[1]          # 撰写者看到编号稿
    assert "建议：改论点甲" in w.prompts[1]      # 反馈带审核者建议


def test_审核者答不全_抛ReviewStop():
    j = Judge({}, skip={("论点", "甲")})
    with pytest.raises(AR.ReviewStop) as ei:
        run_stage(Writer(["甲。"]), j)
    assert len(j.prompts) == RL.JUDGE_TRIES
    assert ei.value.last == "甲。"
    assert ei.value.rounds[0].incomplete


def test_三轮仍致命_进入升级(monkeypatch):
    calls = []

    def fake(judge, judge2, st, rounds, draft, fatal):
        calls.append((judge, judge2, st, rounds, draft, fatal))
        return "最终稿。", ["争议"]

    monkeypatch.setattr(RL, "_escalate", fake)
    j = Judge({"论点": "致命"}, sentences={"论点": (1,)})
    w = Writer(["甲。", "改 S1: 乙。", "改 S1: 丙。"])
    res = run_stage(w, j)
    assert len(calls) == 1
    assert calls[0][4] == "丙。"
    assert len(calls[0][3]) == 3 and calls[0][5]
    assert res.escalated is True and res.draft == "最终稿。" and res.disputes == ["争议"]
    assert res.escalation == {}


def test_dump_不含建议_含句号与轮末剩余():
    j = Judge({"论点": "致命"}, {}, sentences={"论点": (2,)})
    w = Writer(["甲。出货 78 万台。", "改 S2: 出货 77 万台。"])
    res = run_stage(w, j)
    out = RL.dump(res)
    assert "改论点甲" not in out and "建议" not in out
    d = json.loads(out)
    r1, r2 = d["rounds"]
    assert r1["fatal"] and 2 in r1["fatal"][0]["sentences"]
    assert r1["remaining_fatal"] and r2["remaining_fatal"] == []
    assert r2["patches"] == [{"op": "改", "target": 2}]
    assert "出货 77 万台" not in json.dumps(r2["patches"], ensure_ascii=False)
    assert d["escalated"] is False and d["escalation"] == {}
