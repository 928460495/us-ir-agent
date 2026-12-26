"""其他经营费用率作为判断项（KO-1223-2，2026-12-23）：AI 看五年 + 今年各季 + 点名项目，分一次性与经常性，人签。"""
from __future__ import annotations

from decimal import Decimal as D
from pathlib import Path

import pytest

from ir_agent import opex_judg as OJ
from ir_agent.assume import AssumptionSet, Row

ITEM = "其他经营费用率"
JUDG = {"opex_hist": {"years": ["FY2021A", "FY2022A", "FY2023A", "FY2024A", "FY2025A"],
                      ITEM: [.0219, .0283, .0426, .0885, .0263]},
        "other_op_detail": dict(
            n=3, rev=39232, cost=54, ebit=13496,
            quarters=[dict(label="Q1", rev=12472, cost=21), dict(label="Q2", rev=13380, cost=23),
                      dict(label="Q3", rev=13380, cost=10)],
            prev_quarters=[dict(label="Q4", rev=11822, cost=1059)],
            rd=0.0, sga=11167.0, capex=None, named=[dict(name="无形资产减值", hist={"2024-12-31": 886.0, "2025-12-31": 1033.0}, ytd=None)], rem_hist=[])}


def _rows(items):
    return [Row(driver="opex:" + i, year=y, bear=D(".03"), base=D(".02"), bull=D(".01"), bases=[], note="", raw=())
            for i in items for y in range(1, 6)]


def _steady(items):
    return [Row(driver="steady:" + i, year=0, bear=D(".03") if OJ._is_cost(i) else D(".01"), base=D(".02"),
                bull=D(".01") if OJ._is_cost(i) else D(".03"), bases=[], note="", raw=()) for i in items]


def _a(opex, steady):
    a = AssumptionSet(code="KO", labels=[]); a.market = "us"; a.opex_rows, a.steady_rows = _rows(opex), _steady(steady)
    return a


OLD = (("研发费用率", "销售及管理费用率"),
       ("稳态毛利率", "稳态研发费用率", "稳态销售及管理费用率", "终值ROIC溢价"))


def test_只有美股加这一项_A股不变():
    assert ITEM in OJ.OPEX_ITEMS["us"] and ITEM not in OJ.OPEX_ITEMS["cn"]
    assert "稳态" + ITEM in OJ.steady_items("us")


def test_旧文件缺这一项_停下并说清要重跑假设步骤():
    from ir_agent.full import _require_opex
    with pytest.raises(SystemExit) as e:
        _require_opex(_a(*OLD), Path("x/assumptions.json"))
    assert ITEM in str(e.value) and "--assume" in str(e.value) and "均值" in str(e.value)
    _require_opex(_a(OJ.judged_items("us"), OJ.steady_items("us")), Path("x"))        # 新文件放行


def test_提示词给五年_今年各季与点名项目_并要求分开():
    s = OJ.prompt_section("us", JUDG)
    for x in ("8.8%", "FY2024A", "Q3", "0.1%", "无形资产减值", "886", "一次性", "经常性", "剩余季度"):
        assert x in s, x
    assert "一次性" not in OJ.prompt_section("cn", {})


def test_审核规则要求判断一次性与经常性():
    from ir_agent.assume_review import RULES
    assert ITEM in RULES and "一次性" in RULES


def test_营业利润率含这一项_说明不再写不含():
    a = _a(OJ.judged_items("us"), OJ.steady_items("us"))          # 资本开支率、税率不进营业利润率
    out = "\n".join(OJ.margin_lines(a, {c: [.6] * 5 for c in ("bear", "base", "bull")}, {}))
    assert "54.00%" in out and "不含其他经营损益" not in out


def test_回读校验覆盖这一项():
    from ir_agent import dcf
    judg = {"opex_scen": {ITEM: {"base": [.02] * 5, "bear": [.03] * 5, "bull": [.01] * 5}}}
    assert dcf._readback_opex(judg, {"judged": {"oth": [.02] * 5}}, 1e-9) == []
    assert dcf._readback_opex(judg, {"judged": {"oth": [.05] * 5}}, 1e-9)


# ── 首年剩余季度 ──
CAL = {"interim": {"fy_rev": 52073.0, "fy_cogs": 19265.0}, "judg": dict(JUDG)}


def test_首年剩余季度不可能时给理由():
    why = OJ.year1_problem(CAL, sga=.306, rd=0, other=.35)
    assert "剩余季度经营利润率" in why
    assert OJ.year1_problem(CAL, sga=.29, rd=0, other=.02) == ""


def test_没有季度明细或没有锚定时不查():
    assert OJ.year1_problem({"interim": {}, "judg": {}}, sga=.3, rd=0, other=.02) == ""


def test_阶段三把不可能的首年当成算不下去():
    a = _a(OJ.judged_items("us"), OJ.steady_items("us"))
    a.year1_cal = CAL
    for r in a.opex_rows:
        if r.driver.endswith("销售及管理费用率"):
            r.base = D(".5")
    assert any("剩余季度" in x for x in OJ.check(a)[0])
