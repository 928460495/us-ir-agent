"""资本开支率、有效税率、永续增长率进第③步判断项，宽护城河预测期 15 年（设计 2026-12-26 第二版）。不联网。"""
from __future__ import annotations

from decimal import Decimal as D

import pytest

from ir_agent import assume, assume_review as AR, dcf, opex_judg as OJ, spread
from tests.test_assume_opex import US_TEXT

WIDE = {"moats": [{"kind": "网络效应", "strength": "宽"}]}


def _a(extra="", text=US_TEXT, rf=0.05, moat=None):
    a = assume.parse(text + "\n" + extra, 5, us=True)
    a.rf, a.moat = rf, moat or {}
    return a


def test_两项逐年三档_缺一年就算不下去():
    a = _a()
    assert [r.year for r in a.opex_rows if r.driver == "opex:资本开支率"] == [1, 2, 3, 4, 5]
    assert OJ.check(a) == ([], [])
    text = "\n".join(x for x in US_TEXT.splitlines() if "有效税率 | 第3年" not in x)
    assert any("有效税率" in x and "3" in x for x in OJ.check(_a(text=text))[0])


def test_营业利润率不减资本开支与税():
    out = "\n".join(OJ.margin_lines(_a(), {c: [.8] * 5 for c in ("bear", "base", "bull")}))
    assert "31.00%" in out                                   # 80% − 12% − 36% − 1%


def test_写进建模的一块():
    b = OJ.judg_block(_a("假设: 稳态资本开支率 | 稳态 | 5% | 4% | 3% | 扩产结束\n假设: 永续增长率 | 稳态 | 3% | 3% | 3% | 定价权"))
    assert b["opex_scen"]["资本开支率"]["bear"] == [.04] * 5 and b["opex_scen"]["有效税率"]["base"] == [.17] * 5
    assert b["steady"]["稳态资本开支率"]["base"] == .04 and "永续增长率" not in b["steady"]


@pytest.mark.parametrize("line,rf,want", [
    ("", .05, (None, "")),
    ("3% | 3% | 3% | 定价权", .05, (.03, "")),
    ("2% | 2% | 2% | 行业萎缩", .05, (.02, "")),
    ("2% | 3% | 4% | 定价权", .05, "同一个数"),
    ("4% | 4% | 4% | 定价权", .05, "3.50%"),
    ("3% | 3% | 3% | 定价权", .018, "1.80%")])
def test_永续增长率的上限(line, rf, want):
    a = _a(f"假设: 永续增长率 | 稳态 | {line}" if line else "")
    got = OJ.terminal_growth(a, rf)
    assert got == want if isinstance(want, tuple) else got[0] is None and want in got[1]


def test_永续增长率不合格_判断项那一步就停():
    a = _a("假设: 永续增长率 | 稳态 | 4% | 4% | 4% | 定价权")
    assert any("永续增长率" in x for x in OJ.check(a)[0])


def test_超额回报超过三个百分点_只有宽护城河可以():
    text = US_TEXT.replace("终值ROIC溢价 | 稳态 | 1% | 3% | 5%", "终值ROIC溢价 | 稳态 | 1% | 5% | 6%")
    assert any("只有护城河判为宽" in x for x in OJ.check(_a(text=text))[1])
    assert not OJ.check(_a(text=text, moat=WIDE))[1]
    text = text.replace("| 6%", "| 7%")
    assert any("6 个百分点" in x for x in OJ.check(_a(text=text, moat=WIDE))[1])


def test_宽护城河多五年():
    assert dcf.horizon(_a()) == 10 and dcf.horizon(_a(moat=WIDE)) == 15 and dcf.horizon(None) == 10


def test_提示词写出证据与不用填的部分():
    h = {"years": ["FY2024A", "FY2025A"], "资本开支率": [.09, .10], "有效税率": [.18, .22], "dep_rev": [.05, .06],
         "tax_note": "近三年中位数 20%", "ytd_capex": .165, "ppe_rev": .4, "deprate": .13, "g": .025, "steady_capex": .0605}
    p = OJ.prompt_section("us", {"cash_hist": h})
    for x in ("10.0%", "16.5%", "6.0%", "近三年中位数 20%", "一次性税款", "稳态资本开支率", "永续增长率"):
        assert x in p, x
    assert "资本开支率" not in OJ.prompt_section("cn", {})


def test_审核清单与合成都认得():
    a = _a("假设: 稳态资本开支率 | 稳态 | 5% | 4% | 3% | 扩产结束\n假设: 永续增长率 | 稳态 | 3% | 3% | 3% | 定价权")
    items = AR.checklist(a)
    for x in ("资本开支率", "有效税率", "稳态资本开支率", "永续增长率"):
        assert ("取值", x) in items, x
    assert ("取值", "稳态资本开支率") not in AR.checklist(_a())
    keys = [x.key for x in spread.items_of(a)]
    assert "o:资本开支率" in keys and "s:稳态资本开支率" in keys and "s:永续增长率" not in keys


def test_回读认得这两项():
    judg = {"opex_scen": {"资本开支率": {"base": [.02] * 5}, "有效税率": {"base": [.2] * 5}}, "steady": {"稳态资本开支率": {"base": .03}}}
    good = {"judged": {"capex": [.02] * 5, "tax": [.2] * 5}, "steady": {"capex": .03}}
    assert dcf._readback_opex(judg, good, 1e-9) == []
    assert len(dcf._readback_opex(judg, {"judged": {"capex": [.05] * 5, "tax": [.1] * 5}, "steady": {"capex": .09}}, 1e-9)) == 3


def test_中性路径带费用资本开支税率_首年并入已公布季度():
    from types import SimpleNamespace as NS
    row = lambda k, y, v: NS(driver=f"opex:{k}", year=y, base=v)
    a = NS(market="us", opex_rows=[row(k, y, v) for k, v in (("研发费用率", .1), ("销售及管理费用率", .2), ("其他经营费用率", .0),
                                                              ("资本开支率", .08), ("有效税率", .2)) for y in (1, 2)],
           year1_cal={"interim": {"fy_rev": 100.0}, "judg": {"other_op_detail": dict(n=3, rev=75.0, rd=9.0, sga=15.0, cost=1.0, capex=3.0)}})
    p = OJ.base_paths(a, 2)
    assert p["opex"] == [pytest.approx((25 + .3 * 25) / 100), pytest.approx(.3)]
    assert p["capex"][0] == pytest.approx((3 + 2) / 100) and p["tax"] == [.2, .2]
    assert OJ.base_paths(NS(market="us", opex_rows=a.opex_rows[:3]), 2) == {}
