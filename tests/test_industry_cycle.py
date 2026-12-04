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


# ── Task 2：方向与行业官方统计段 ─────────────────────────────

from types import SimpleNamespace                                   # noqa: E402

from ir_agent import cycle                                          # noqa: E402
from ir_agent.ledger import Fact, FactLedger, Method                # noqa: E402

SALES, INV = fred._IND["auto_sales"], fred._IND["auto_inventory_sales"]


def _put(led, spec, vals, periods=None):
    periods = periods or [f"2026-{m:02d}" for m in range(10 - len(vals) + 1, 11)]
    for per, v in zip(periods, vals):
        led.put(Fact(key=spec.key, value=D(v), unit=spec.unit, period=per, as_of=date(2026, 10, 20),
                     source_id="fred_x", method=Method.REPORTED))


def _dir(vals, spec=SALES):
    led = FactLedger()
    _put(led, spec, vals)
    [r] = cycle.industry_readings([(spec, "需求")], led, AS_OF)
    return r.direction


def test_方向_回升回落持平():
    assert _dir(["0.01", "0.02", "0.05"]) == cycle.Direction.UP
    assert _dir(["0.05", "0.04", "0.01"]) == cycle.Direction.DOWN
    assert _dir(["0.020", "0.021", "0.022"]) == cycle.Direction.FLAT
    assert _dir(["2.50", "2.51", "2.51"], INV) == cycle.Direction.FLAT          # 原值阈值 0.02
    assert _dir(["2.40", "2.45", "2.55"], INV) == cycle.Direction.UP


def test_库存销售比显示原值不乘百分比():
    led = FactLedger()
    _put(led, INV, ["2.40", "2.45", "2.55"])
    [r] = cycle.industry_readings([(INV, "库存")], led, AS_OF)
    assert "2.55" in r.human() and "%" not in r.human()
    assert "[[macro.ind_auto_inventory_sales@2026-10]]" in r.prompt() and "回升" in r.prompt()
    assert "（库存）" in r.prompt()


def test_同比显示百分比():
    led = FactLedger()
    _put(led, SALES, ["0.01", "0.02", "-0.035"])
    [r] = cycle.industry_readings([(SALES, "需求")], led, AS_OF)
    assert "-3.50%" in r.human() and "2026-10" in r.human()


def test_季度序列按季度期间取最近三期():
    spec = fred._IND["defense_spending"]
    led = FactLedger()
    _put(led, spec, ["0.01", "0.02", "0.04"], ["2025Q4S", "2026Q1S", "2026Q2S"])
    [r] = cycle.industry_readings([(spec, "需求")], led, AS_OF)
    assert r.period == "2026Q2S" and r.direction == cycle.Direction.UP


def test_账本里没有的序列不出行():
    assert cycle.industry_readings([(SALES, "需求")], FactLedger(), AS_OF) == []


def _peers(ff49):
    return SimpleNamespace(classification=SimpleNamespace(used_path=f"FF49-{ff49} 某行业"))


def test_无登记行业输出原因且不调FRED(monkeypatch):
    from ir_agent import full
    monkeypatch.setattr(fred, "fetch_industry_stats", lambda *a: (_ for _ in ()).throw(AssertionError))
    r = SimpleNamespace(ledger=FactLedger(), store=None)
    human, prompt = full._industry_stats_us(_peers(48), r, AS_OF, [])
    assert "无行业官方统计" in human and fred.NO_INDUSTRY_STATS[48] in human
    assert prompt == human
    human, prompt = full._industry_stats_us(SimpleNamespace(classification=SimpleNamespace(used_path="SIC")),
                                            r, AS_OF, [])
    assert "未能确定 FF49 行业" in human and prompt == human


def test_行业段给模型方向与占位符(monkeypatch):
    from ir_agent import full
    src = FactLedger()
    _put(src, SALES, ["0.05", "0.03", "-0.02"])
    _put(src, INV, ["2.40", "2.45", "2.55"])
    got = [src.get(k, p, as_of=AS_OF) for k, p in src._facts]                 # noqa: SLF001
    monkeypatch.setattr(fred, "fetch_industry_stats", lambda ff49, as_of, store: (got, []))
    r = SimpleNamespace(ledger=FactLedger(), store=None)
    errs: list[str] = []
    human, prompt = full._industry_stats_us(_peers(23), r, AS_OF, errs)
    assert prompt.startswith("行业官方统计（当时公布的版本；方向看最近三期首末之差）")
    assert "汽车总销量同比（经济分析局，季调年化）（需求）　[[macro.ind_auto_sales_yoy@2026-10]]　方向：回落" in prompt
    assert "[[macro.ind_auto_inventory_sales@2026-10]]　方向：回升" in prompt
    assert "-2.00%" in human and "2.55" in human and not errs
    assert r.ledger.get("macro.ind_auto_sales_yoy", "2026-10", as_of=AS_OF).value == D("-0.02")


# ── Task 3：宏观定性的「行业周期」一行 ─────────────────────────

from ir_agent import macro_view as MV                               # noqa: E402

LINE = "行业周期: 放缓 | 滞后 | 汽车总销量同比 [[macro.ind_auto_sales_yoy@2026-10]] 回落，库存销售比回升"


def test_解析行业周期一行():
    v = MV.parse(f"政策取向: 宽松 | x\n{LINE}")
    assert v.industry_cycle == MV.IndustryCycle("放缓", "滞后", LINE.split(" | ", 2)[2])
    s = v.summary()
    assert "行业周期：放缓（与总量周期滞后）" in s
    assert s.index("政策取向") < s.index("行业周期")


def test_行业周期写依据不足也读进来():
    v = MV.parse("行业周期: 扩张 | 同步 | 依据不足：没有行业官方统计，同业聚合未取到")
    assert v.industry_cycle and v.industry_cycle.basis.startswith("依据不足")


def test_行业周期取值不合规只记说明():
    v = MV.parse("行业周期: 景气 | 同步 | x")
    assert v.industry_cycle is None and any("复苏/扩张/放缓/收缩" in n for n in v.read_notes)
    v = MV.parse("行业周期: 扩张 | 正相关 | x")
    assert v.industry_cycle is None and any("同步/领先/滞后/背离" in n for n in v.read_notes)
    v = MV.parse("行业周期: 扩张 | 同步")
    assert v.industry_cycle is None and any("字段不足" in n for n in v.read_notes)


def test_缺行业周期不抛_交审核者():
    v = MV.parse("政策取向: 宽松 | x")
    assert v.industry_cycle is None
    assert any("没有给出行业周期" in f for f in MV.facts(v, FactLedger(), AS_OF))


def test_审核清单含行业周期():
    items = MV.checklist(MV.parse(LINE))
    assert items[:2] == [("取向", "政策取向"), ("行业", "行业周期")]
    assert "行业" in MV.KINDS
    assert "行业周期" in MV.RULES and "方向" in MV.RULES


def test_提示词含行业周期必填说明():
    assert "行业周期: <复苏|扩张|放缓|收缩> | <同步|领先|滞后|背离> | <依据>" in MV.PROMPT
    assert "依据不足" in MV.PROMPT
    assert MV.PROMPT.index("政策取向: <") < MV.PROMPT.index("行业周期: <") < MV.PROMPT.index("二、传导路径")
    assert "行业周期的领先指标" in MV.PROMPT


def test_A股行业段写明无代码接入():
    b = MV.industry_block("行业整体营收同比 [[industry.revenue_yoy@2025FY]]", us=False)
    assert "A 股无代码接入的行业官方统计" in b and "industry.revenue_yoy" in b
    assert b.startswith("行业资料")


def test_美股行业段带入官方统计():
    b = MV.industry_block("行业官方统计（当时公布的版本…）\n  汽车 [[macro.ind_auto_sales_yoy@2026-10]]", us=True)
    assert "A 股" not in b and "macro.ind_auto_sales_yoy" in b


def test_行业资料为空时写明():
    assert "本次未取到" in MV.industry_block("", us=True)


def test_assess把行业段交给撰写者与审核者():
    from judge_stub import Judge
    from ir_agent.sources.external import Corpus, Document, Tier
    c = Corpus(as_of=AS_OF)
    c.add(Document(doc_id="M1", url="https://example.com/m", title="宏观周报", publisher="甲证券",
                   tier=Tier.SELLSIDE, published=date(2026, 10, 1), retrieved=AS_OF, text="央行降息。"))

    class Client:
        prompts: list = []

        def __call__(self, p):
            self.prompts.append(p)
            return f"政策取向: 宽松 | 「央行降息」\n{LINE}"
    cl, judge = Client(), Judge()
    block = MV.industry_block("行业官方统计 [[macro.ind_auto_sales_yoy@2026-10]]", us=True)
    v, ev = MV.assess(cl, c, FactLedger(), AS_OF, judge=judge, industry=block, max_rounds=1)
    assert block in cl.prompts[0] and block in ev and block in judge.prompts[0]
    assert v.industry_cycle.phase == "放缓"


# ── Task 4：宏观定性接上行业资料 ────────────────────────────────

def _macro_r(code):
    from ir_agent.sources.external import Corpus, Document, Tier
    c = Corpus(as_of=AS_OF)
    c.add(Document(doc_id="M1", url="https://example.com/m", title="宏观周报", publisher="甲证券",
                   tier=Tier.SELLSIDE, published=date(2026, 10, 1), retrieved=AS_OF, text="央行降息。"))
    return SimpleNamespace(code=code, corpus=c, ledger=FactLedger(), period="2025FY")


def _spy_assess(monkeypatch):
    seen = {}

    def assess(*a, **k):
        seen.update(k)
        return MV.MacroView(), ""
    monkeypatch.setattr(MV, "assess", assess)
    return seen


def test_宏观定性拿到行业段_美股(monkeypatch):
    from ir_agent import full
    seen = _spy_assess(monkeypatch)
    full._load_macro_view(_macro_r("TSLA"), AS_OF, None, "宏观",
                          industry="行业官方统计 [[macro.ind_auto_sales_yoy@2026-10]]")
    assert "macro.ind_auto_sales_yoy" in seen["industry"] and "A 股" not in seen["industry"]


def test_宏观定性拿到行业段_A股写明无代码接入(monkeypatch):
    from ir_agent import full
    seen = _spy_assess(monkeypatch)
    monkeypatch.setattr(fred, "fetch_series_asof", lambda *a, **k: (_ for _ in ()).throw(AssertionError))
    full._load_macro_view(_macro_r("600519"), AS_OF, None, "宏观",
                          industry="行业整体营收同比 [[industry.revenue_yoy@2025FY]]")
    assert "A 股无代码接入的行业官方统计" in seen["industry"] and "industry.revenue_yoy" in seen["industry"]


def test_阶段调用处把行业资料传给宏观定性(monkeypatch, tmp_path):
    from ir_agent import full
    from ir_agent.sources.external import Corpus
    got = {}
    monkeypatch.setattr(full, "_collect_module", lambda *a, **k: [])
    monkeypatch.setattr(full, "_business_brief", lambda code, r: "")
    monkeypatch.setattr(full, "_industry_path", lambda code: "某行业")
    monkeypatch.setattr(full, "make_client", lambda **k: SimpleNamespace(total_cost_usd=0.0))
    monkeypatch.setattr(full, "_load_strategy", lambda *a, **k: ("战略", "战略", ""))
    monkeypatch.setattr(full, "_load_value_chain", lambda *a, **k: ("产业链", "产业链", ""))

    def macro(*a, **k):
        got.update(k)
        return "宏观", "宏观", ""
    monkeypatch.setattr(full, "_load_macro_view", macro)
    md, pr = {}, {"宏观": "", "行业": "行业整体营收同比 [[industry.revenue_yoy@2025FY]]"}
    r = SimpleNamespace(code="600519", quotes=None, corpus=Corpus(as_of=AS_OF), as_of=AS_OF)
    full._analyse_qualitative("600519", r, AS_OF, None, md, pr, [], out=tmp_path, stops=[],
                              statuses=[], research_client="client")
    assert got["industry"] == pr["行业"]


# ── Task 5：开放网络栏位与撰写规则 ──────────────────────────────

from ir_agent.sources import openweb                                # noqa: E402

CN_SLOTS = {"政策与监管", "需求领先指标", "竞争格局与份额", "替代品与新进入者", "公司重大动态",
            "行业规模与增速", "上下游价格与供需"}
US_SLOTS = {"政策监管与诉讼", "需求领先指标", "竞争格局", "替代品与新进入者", "公司重大动态",
            "需求与规模", "价格与成本", "客户与合同"}


def test_美股领先指标栏位找行业周期():
    t = openweb.THEME_GUIDE_US["需求领先指标"]
    assert t is openweb._LEADING_US
    assert "行业周期位置" in t and "行业协会" in t and "库存销售比" in t and "汽车销量" in t


def test_A股领先指标栏位找统计局月度发布():
    t = openweb.THEME_GUIDE_CN["需求领先指标"]
    assert "行业周期位置" in t and "国家统计局月度发布" in t and "产能利用率" in t


def test_栏位个数不变():
    assert set(openweb.THEME_GUIDE_CN) == CN_SLOTS and set(openweb.THEME_GUIDE_US) == US_SLOTS


def test_撰写规则以行业周期一行为准():
    from ir_agent.analyst import INDUSTRY_CYCLE_RULE, FactCatalog, build_prompt
    assert "以宏观定性的「行业周期」一行为准" in INDUSTRY_CYCLE_RULE and "依据不足" in INDUSTRY_CYCLE_RULE
    for code in ("600183", "TSLA"):
        for brief in (True, False):
            assert INDUSTRY_CYCLE_RULE in build_prompt(FactCatalog(entries=[]), code=code,
                                                       period="2025FY", brief=brief)


# ── 最终审查修复（2026-12-04）──────────────────────────────────

def test_关系一格带标签也读进来():
    """终审 I1：模板曾写「<与总量周期的关系：同步|…>」，模型照抄标签整行被丢。"""
    for cell in ("与总量周期的关系：领先", "与总量周期：背离", "关系: 同步"):
        v = MV.parse(f"行业周期: 阶段：扩张 | {cell} | 依据甲")
        assert v.industry_cycle and v.industry_cycle.phase == "扩张", cell
        assert v.industry_cycle.relation in MV.RELATIONS


def test_模板第二格只列四个取值():
    assert "行业周期: <复苏|扩张|放缓|收缩> | <同步|领先|滞后|背离> | <依据>" in MV.PROMPT


def test_阅读版把行业周期排成小节_审核意见挂上():
    """终审 I2：阅读版不认这一行，审核意见落进「其他审核意见」。"""
    from ir_agent.fieldview import layout
    from ir_agent.methodology_review import ReviewResult, Verdict
    out = layout("macro_view", "政策取向: 宽松 | 甲\n行业周期: 放缓 | 滞后 | 依据乙",
                 ReviewResult(verdicts=[Verdict("行业", "行业周期", "提醒", "理由丙", "", "")]))
    assert "行业周期: 放缓 | 滞后" not in out and "其他审核意见" not in out
    assert out.index("### 行业周期") < out.index("理由丙")
    assert "| 行业周期 | — | 放缓 滞后 |" in out and "**依据**：依据乙" in out


def test_期数不足不判方向():
    """终审 I3：只有一两期时不能报「持平」。"""
    led = FactLedger()
    _put(led, SALES, ["0.01", "0.03"])
    [r] = cycle.industry_readings([(SALES, "需求")], led, AS_OF)
    assert r.direction is None
    assert "期数不足，不判方向" in r.prompt() and "持平" not in r.prompt()
    assert "期数不足" in r.human()


def test_房地产需求端用新屋销售():
    """全量探测：成屋销售（EXHOSLUSM495S）不在 ALFRED 版本库、只有最近 14 期，当时版本取回 HTTP 400。"""
    sids = {s.series_id for s in fred.industry_series(47)}
    assert "EXHOSLUSM495S" not in sids and "HSN1F" in sids
    assert dict((s.series_id, e) for s, e in fred.industry_rows(47))["HSN1F"] == "需求"


def test_拖欠率标签写明上行即信用恶化():
    assert "上行表示信用恶化" in fred.IND_LABELS["macro.ind_loan_delinquency"]


def test_登记行业取数失败时写明未取到(monkeypatch):
    """终审 Minor 1（升为 Important）：返回空串时宏观定性会把已登记行业当成「无代码接入」。"""
    from ir_agent import full
    from ir_agent.sources.macro import MacroUnavailable
    monkeypatch.setattr(fred, "fetch_industry_stats",
                        lambda *a: (_ for _ in ()).throw(MacroUnavailable("缺 FRED_API_KEY")))
    r = SimpleNamespace(ledger=FactLedger(), store=None)
    errs: list[str] = []
    human, prompt = full._industry_stats_us(_peers(23), r, AS_OF, errs)
    assert "本次未取到" in prompt and prompt == human and errs
    monkeypatch.setattr(fred, "fetch_industry_stats", lambda *a: ([], []))
    human, prompt = full._industry_stats_us(_peers(23), r, AS_OF, [])
    assert "本次未取到" in prompt
