"""稳态费用率的同业参照（第二批第 5 项，仅美股）：与本司同口径；没披露不当作 0；少于 4 家不给中位数。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal as D

from ir_agent import opex_judg as OJ
from ir_agent import opex_peers as OP
from ir_agent.ledger import Fact, Method

AS_OF = date(2026, 12, 1)
YEARS = ["2023FY", "2024FY", "2025FY"]
RD, SGA = "研发费用率", "销售及管理费用率"


def _co(rev=(80, 90, 100), when=None, **kw):
    """一家同业：科目 → 三年取值（None 为没报）。"""
    out = {}
    for k, vs in {"revenue": rev, **kw}.items():
        for p, v in zip(YEARS, vs):
            if v is not None:
                out[(k, p)] = Fact(k, D(str(v)), "美元", p, when or date(int(p[:4]) + 1, 2, 1), "s", Method.REPORTED,
                                   currency="USD")
    return out


def _five():
    return {f"P{i}": _co(rd_expense=(8 * i, 9 * i, 10 * i), sga_expense=(16, 18, 20)) for i in range(1, 6)}


def _build(st, **kw):
    return OP.build(st, list(st), {k: k + " Inc" for k in st}, YEARS, AS_OF, **kw)


def test_中位数_四分位_家数():
    d = _build(_five())["items"][RD]
    assert (d["n"], d["median3"], d["q1"], d["q3"], d["latest_median"]) == (5, 0.3, 0.2, 0.4, 0.3)


def test_销售与管理分开报的先相加_只报一项的不算():
    st = _five()
    st["P1"] = _co(selling_expense=(8, 9, 10), admin_expense=(4, 4.5, 5))
    st["P2"] = _co(admin_expense=(4, 4.5, 5))
    got = _build(st)
    rows = {c["code"]: c for c in got["companies"]}
    assert rows["P1"][SGA]["median3"] == 0.15 and rows["P2"][SGA]["median3"] is None
    assert rows["P2"][SGA]["status"] == "只报其中一项" and got["items"][SGA]["n"] == 4


def test_没有标准科目_写明取不到_不当作零():
    st = _five()
    st["P1"] = _co(sga_expense=(16, 18, 20))
    got = _build(st)
    assert {c["code"]: c for c in got["companies"]}["P1"][RD] == {"latest": None, "median3": None, "status": "标准科目没有数据（未披露，或用了自定义科目）"}
    assert got["items"][RD]["n"] == 4 and got["items"][RD]["median3"] == 0.35


def test_少于四家_不给中位数_只列各家():
    st = dict(list(_five().items())[:3])
    got = _build(st)
    assert got["items"][RD] == {"n": 3, "latest_median": None, "median3": None, "q1": None, "q3": None}
    text = "\n".join(OP.lines(got))
    assert "只有 3 家" in text and "P1 Inc" in text and "中位数 " not in text.split("各家")[0]


def test_本公司不进同业():
    st = _five()
    got = _build(st, target="P5")
    assert got["items"][RD]["n"] == 4 and all(c["code"] != "P5" for c in got["companies"])


def test_时点之后才公布的不用():
    st = _five()
    st["P1"] = _co(rd_expense=(8, 9, 10), when=date(2027, 1, 1))
    assert _build(st)["items"][RD]["n"] == 4


def test_三年不齐_不算三年中位数_最近一年照列():
    st = _five()
    st["P1"] = _co(rd_expense=(None, 9, 10))
    c = {c["code"]: c for c in _build(st)["companies"]}["P1"]
    assert c[RD]["latest"] == 0.1 and c[RD]["median3"] is None and "年份不足" in c[RD]["status"]


def test_说明写营收规模_增速_与参照的限制():
    text = "\n".join(OP.lines(_build(_five())))
    assert "+11.1%" in text and "不是默认值" in text and "商业模式" in text
    assert "其他经营费用率" in text and "不可比" in text


def test_提示词里有同业数_没有同业时说明():
    judg = {"opex_hist": {"years": ["2025"], RD: [0.2], SGA: [0.2]}, "opex_peers": _build(_five())}
    text = OJ.prompt_section("us", judg)
    assert text.count("同业三年中位数 30.0%") == 1 and "P1 Inc" in text and "四分位" in text
    assert "同业" in OJ.prompt_section("us", {}) and "没有取到" in OJ.prompt_section("us", {})
    assert "没有取到" not in OJ.prompt_section("cn", {})


def _a(rd, note="规模效应"):
    from ir_agent import assume
    a = assume.AssumptionSet(code="NVDA", labels=["2026E"])
    a.market = "us"
    txt = "\n".join(f"假设: 稳态{x} | 稳态 | {v} | {v} | {v} | {note}" for x, v in
                    ((RD, rd), (SGA, "20%"), ("其他经营费用率", "0%")))
    a.opex_rows, a.steady_rows, _ = OJ.parse(txt, "us")
    a.opex_peers = _build(_five())
    return a


def test_稳态值在四分位之外_没写理由就提醒审核者():
    got = OJ.check(_a("10%"))[1]
    assert any("稳态研发费用率" in x and "四分位" in x for x in got)


def test_四分位之外但理由里说明了与同业的差别_不提醒():
    assert not any("四分位" in x for x in OJ.check(_a("10%", "低于同业：研发集中在单一架构"))[1])


def test_四分位之内_或没有同业数_不提醒():
    assert not any("四分位" in x for x in OJ.check(_a("30%"))[1])
    a = _a("10%")
    a.opex_peers = {}
    assert not any("四分位" in x for x in OJ.check(a)[1])


def test_存档带同业数_旧存档没有也能读_清单里看得到():
    from ir_agent import assume
    a = _a("30%")
    d = assume.to_json(a)
    assert d["opex_peers"]["items"][RD]["n"] == 5
    b, _ = assume.from_json(d)
    assert b.opex_peers == a.opex_peers and "同业三年中位数 30.0%" in "\n".join(OJ.describe_lines(b))
    d.pop("opex_peers")
    b, _ = assume.from_json(d)
    assert b.opex_peers == {} and "同业" not in "\n".join(OJ.describe_lines(b))


def test_从研究结果取同业_缺任何一块都不报错():
    from types import SimpleNamespace as NS
    st = _five()
    r = NS(code="NVDA", comps_codes=list(st), peer_statements=st, peer_books={k: NS(name=k) for k in st})
    assert OP.from_result(r, "2025FY", AS_OF)["items"][RD]["n"] == 5
    assert OP.from_result(NS(code="NVDA"), "2025FY", AS_OF) == {}
    assert OP.from_result(r, None, AS_OF) == {}
