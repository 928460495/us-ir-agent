"""客户与供应商集中度（第三批第 4 项）。A 股读年报原文，美股读 XBRL 标签与 10-K 正文。不联网、不调模型。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent.sources import concentration as C

# ---------- A 股：四种写法都取自真实年报（2025 年报） ----------
SSE = """A.公司主要销售客户及主要供应商情况
√适用 □不适用
前五名客户销售额1,704,578.78万元，占年度销售总额
10.10%；其中前五名客户销售额中关联方销售额635,829.28万元，占年度销售总额3.77%。
前五名供应商采购额348,825.84万元，占年度采购总额38.12%；其中前五名供应商采购额中关联方采购额
139,283.25万元，占年度采购总额15.22%。
B.报告期内向单个客户的销售比例超过总额的50%、前5名客户中存在新增客户的或严重依赖于少数客户的情形 □适用 √不适用"""
SSE_ZERO = "前五名客户销售额828,049.37万元，占年度销售总额29.71%；其中前五名客户销售额中关联方销售额0万元，占年度销售总额0。前五名供应商采购额508,841.63万元，占年度采购总额27.45%；其中前五名供应商采购额中关联方采购额0万元，占年度采购总额0。广东"
SZSE = """公司主要销售客户情况
前五名客户合计销售金额（元） 18,076,551,955.87
前五名客户合计销售金额占年度销售总额比例 55.53%
前五名客户销售额中关联方销售额占年度销售总额比例 6.13%
公司前5大客户资料
序号 客户名称 销售额（元） 占年度销售总额比例
1 第一名 4,727,846,357.80 14.52%
2 第二名 4,335,071,821.34 13.32%
公司主要供应商情况
前五名供应商合计采购金额（元） 10,541,385,868.66
前五名供应商合计采购金额占年度采购总额比例 41.13%
前五名供应商采购额中关联方采购额占年度采购总额比例 0.00%
公司前5名供应商资料
序号 供应商名称 采购额（元） 占年度采购总额比例
1 第一名 3,642,164,989.46 14.21%
2 第二名 2,486,656,745.82 9.70%"""
HK = """（8）主要销售客户
2025年，本集团对前五大客户的收入合计为175,471百万元，占本集团营业收入的59.5%。其中，本集团对关联方的收入为95,358百万元，占本集团营业收入的32.3%。
（9）主要供应商
2025年，本集团对前五大供应商的采购额合计为46,351百万元，占全年采购总额的25.8%（少于30%）。其中，本集团对关联方的采购额为25,784百万元，占全年采购总额的14.4%。"""
RECEIVABLE = "应收账款中，欠款金额前五大客户的应收账款占本公司应收账款总额的62.91%（比较期：66.81%）。对前五大外部煤炭客户销售量为198.6百万吨，占煤炭销售总量的46.1%。"


def _a(text):
    return {(x.side, x.who): (x.pct, x.base) for x in C.parse_annual(text).rows}


class TestAnnual:
    def test_沪市写法_合计与关联方(self):
        assert _a(SSE) == {("客户", "前五名合计"): (D("0.1010"), "年度销售总额"), ("客户", "前五名中的关联方"): (D("0.0377"), "年度销售总额"),
                           ("供应商", "前五名合计"): (D("0.3812"), "年度采购总额"), ("供应商", "前五名中的关联方"): (D("0.1522"), "年度采购总额")}

    def test_沪市_关联方写成0没有百分号(self):
        got = _a(SSE_ZERO)
        assert got["客户", "前五名合计"][0] == D("0.2971") and got["客户", "前五名中的关联方"][0] == 0
        assert got["供应商", "前五名合计"][0] == D("0.2745") and got["供应商", "前五名中的关联方"][0] == 0

    def test_深市写法_另有第一大(self):
        got = _a(SZSE)
        assert got["客户", "前五名合计"][0] == D("0.5553") and got["客户", "前五名中的关联方"][0] == D("0.0613")
        assert got["客户", "第一大"] == (D("0.1452"), "年度销售总额") and got["供应商", "第一大"] == (D("0.1421"), "年度采购总额")

    def test_港式写法_神华(self):
        got = _a(HK)
        assert got["客户", "前五名合计"] == (D("0.595"), "营业收入") and got["客户", "前五名中的关联方"][0] == D("0.323")
        assert got["供应商", "前五名合计"] == (D("0.258"), "全年采购总额") and got["供应商", "前五名中的关联方"][0] == D("0.144")

    def test_应收占比与销售量占比不当成收入占比(self):
        c = C.parse_annual(RECEIVABLE)
        assert c.rows == [] and c.state("客户") == C.MISSING

    def test_只取到一边_另一边写没有取到(self):
        c = C.parse_annual(SSE.split("前五名供应商")[0])
        assert c.state("客户") == C.FOUND and c.state("供应商") == C.MISSING


# ---------- 美股：XBRL 标签 ----------
def _xml(rows, end="2026-01-25", start="2025-01-27"):
    ctx, facts = [], []
    for i, (pct, dims, *when) in enumerate(rows):
        s, e = when[0] if when else (start, end)
        per = f"<startDate>{s}</startDate><endDate>{e}</endDate>" if s else f"<instant>{e}</instant>"
        mem = "".join(f'<xbrldi:explicitMember dimension="{k}">{v}</xbrldi:explicitMember>' for k, v in dims.items())
        ctx.append(f'<context id="c{i}"><entity><identifier scheme="x">1</identifier><segment>{mem}</segment></entity><period>{per}</period></context>')
        facts.append(f'<us-gaap:ConcentrationRiskPercentage contextRef="c{i}" unitRef="pure">{pct}</us-gaap:ConcentrationRiskPercentage>')
    return ('<xbrl xmlns="http://www.xbrl.org/2003/instance" xmlns:xbrldi="http://xbrl.org/2006/xbrldi" '
            'xmlns:us-gaap="http://fasb.org/us-gaap/2025">' + "".join(ctx + facts) + "</xbrl>")


def _d(bench, who=None, kind="CustomerConcentrationRisk", **more):
    d = {"us-gaap:ConcentrationRiskByBenchmarkAxis": f"us-gaap:{bench}Member", "us-gaap:ConcentrationRiskByTypeAxis": f"us-gaap:{kind}Member"}
    if who:
        d["srt:MajorCustomersAxis"] = f"x:{who}Member"
    return {**d, **{k.replace("_", ":"): v for k, v in more.items()}}


def _us(rows, **kw):
    return [(x.side, x.who, x.pct, x.base) for x in C.parse_instance(_xml(rows, **kw)).rows]


class TestInstance:
    def test_NVDA_收入与应收分开_地区行不要_重复只留一条(self):
        seg = {"us-gaap_StatementBusinessSegmentsAxis": "nvda:ComputeAndNetworkingSegmentMember"}
        geo = {"srt_StatementGeographicalAxis": "country:TW"}
        rows = [(0.25, _d("AccountsReceivable", "CustomerOne"), (None, "2026-01-25")),
                (0.76, _d("SalesRevenueNet", "UnitedStatesAndEuropeBasedEndCustomers", **geo)),
                (0.31, _d("SalesRevenueNet", **{"srt_StatementGeographicalAxis": "us-gaap:NonUsMember"})),
                (0.22, _d("SalesRevenueNet", "CustomerOne", **seg)), (0.14, _d("SalesRevenueNet", "CustomerTwo", **seg)),
                (0.22, _d("SalesRevenueNet", "CustomerOne", **seg))]
        assert _us(rows) == [("客户", "CustomerOne", D("0.22"), "收入"), ("客户", "CustomerTwo", D("0.14"), "收入"),
                             ("客户", "CustomerOne", D("0.25"), "应收账款")]
        assert C.parse_instance(_xml(rows)).rows[0].scope == "ComputeAndNetworkingSegment"

    def test_XLAB_类型标成客户_按分母认出是供应商(self):
        got = _us([(0.31, _d("Purchase", "SupplierB")), (0.773, _d("AccountsPayable", "SupplierC"), (None, "2026-01-25"))])
        assert got == [("供应商", "SupplierB", D("0.31"), "采购"), ("供应商", "SupplierC", D("0.773"), "应付账款")]

    def test_苹果的非贸易应收不是采购集中度_不收(self):
        got = _us([(0.45, _d("NonTradeReceivable", "VendorOne", "CreditConcentrationRisk"), (None, "2026-01-25")),
                   (0.13, _d("TradeAccountsReceivable", "CustomerOne", "CreditConcentrationRisk"), (None, "2026-01-25"))])
        assert got == [("客户", "CustomerOne", D("0.13"), "应收账款")]

    def test_PLTR_地区_固定资产_下限_合计都不收(self):
        g = "GeographicConcentrationRisk"
        got = _us([(0.74, _d("SalesRevenueNet", None, g, srt_StatementGeographicalAxis="country:US")), (1.0, _d("SalesRevenueNet", None, g)),
                   (0.1, _d("SalesRevenueNet", None, g, srt_RangeAxis="srt:MinimumMember")),
                   (0.73, _d("PropertyPlantAndEquipment", None, g, srt_StatementGeographicalAxis="country:US")),
                   (0.25, _d("AccountsReceivableBenchmark", "CustomerI"), (None, "2026-01-25"))])
        assert got == [("客户", "CustomerI", D("0.25"), "应收账款")]

    def test_只取最近一个财年_不取往年与单季(self):
        got = _us([(0.20, _d("SalesRevenueNet", "CustomerA"), ("2024-01-29", "2025-01-26")), (0.18, _d("SalesRevenueNet", "CustomerA")),
                   (0.5, _d("SalesRevenueNet", "CustomerA"), ("2025-10-27", "2026-01-25"))])
        assert got == [("客户", "CustomerA", D("0.18"), "收入")]

    def test_没有标签(self):
        c = C.parse_instance(_xml([]))
        assert c.rows == [] and c.state("客户") == C.MISSING


# ---------- 美股：10-K 正文 ----------
@pytest.mark.parametrize("text,state", [
    ("No customer represented 10% or more of total revenue for the years ended December 31, 2025, 2024, and 2023.", C.NONE),       # META
    ("For all periods presented, there were no customers that represented at least 10% of net revenue.", C.NONE),                      # ADBE
    ("No single customer accounted for more than 10% of our revenue in the years ended December 31, 2023, 2024, or 2025.", C.NONE),    # NET
    ("There were no customers that individually exceeded 10% of our total revenues for the year ended December 31, 2023.", C.MISSING),  # NOW：只说往年
    ("No other customer or distributor represented more than 10% of our total net sales as of December 31, 2025.", C.PASSAGE),         # COCO：另有大客户
    ("Two of our customers accounted for more than 10% of our sales for the year ended December 31, 2025.", C.PASSAGE),                # ANET
    ("We may lose customers.", C.MISSING)])
def test_正文的三种说法(text, state):
    c = C.add_passages(C.parse_instance(_xml([])), "Item 1. Business\n" + text, 2025)
    assert c.state("客户") == state and c.state("供应商") == C.MISSING
    assert bool(c.passages) is (state != C.MISSING)


def test_应收没有大客户_不等于收入没有(self=None):
    c = C.add_passages(C.parse_instance(_xml([])), "No customer represented 10% or more of accounts receivable, net as of December 31, 2025.", 2025)
    assert c.state("客户") == C.PASSAGE


def test_有标签时_正文原话仍一并给(self=None):
    c = C.parse_instance(_xml([(0.25, _d("AccountsReceivable", "CustomerI"), (None, "2026-01-25"))]))
    C.add_passages(c, "For the years ended December 31, 2025, 2024, and 2023, no customer represented 10% or more of total revenue.", 2025)
    assert c.state("客户") == C.FOUND and "no customer" in C.render(c, "2025FY")


# ---------- 入账与给写作者的文字 ----------
class TestRender:
    def test_每个数写明分母_用占位符(self):
        t = C.render(C.parse_annual(SZSE), "2025FY")
        assert "[[conc.customer.top5@2025FY]]" in t and "年度销售总额" in t and "年度采购总额" in t
        assert "55.53" not in t, "数字走账本占位符，不直接写进材料"
        assert "分母不同" in t and "集中不等于议价弱" in t

    def test_没有取到_不能说成分散(self):
        t = C.render(C.parse_annual(""), "2025FY")
        assert "没有取到前五名客户占比，不能据此说客户分散。" in t and "没有取到前五名供应商占比，不能据此说供应商分散。" in t

    def test_没读过年报也一样(self):
        assert "没有取到" in C.render(None, "2025FY")

    def test_公司写明没有(self):
        c = C.add_passages(C.parse_instance(_xml([])), "No customer represented 10% or more of total revenue for 2025.", 2025)
        t = C.render(c, "2025FY")
        assert "公司写明没有" in t and "No customer represented" in t

    def test_入账_键与中文名(self):
        fs = C.facts(C.parse_annual(SSE), "2025FY", date(2026, 4, 3), "sid")
        assert {f.key: f.value for f in fs}["conc.supplier.top5"] == D("0.3812")
        assert all(f.unit == "ratio" and f.period == "2025FY" for f in fs)
        assert C.label("conc.customer.top5") == "前五名客户占比（占年度销售总额或营业收入）"
        assert C.label("conc.customer.CustomerOne.ar") == "客户 CustomerOne 占应收账款比例" and C.label("revenue") is None

    def test_同一客户不同分部不撞键(self):
        a = {"us-gaap_StatementBusinessSegmentsAxis": "x:AMember"}
        b = {"us-gaap_StatementBusinessSegmentsAxis": "x:BMember"}
        c = C.parse_instance(_xml([(0.2, _d("SalesRevenueNet", "CustomerOne", **a)), (0.1, _d("SalesRevenueNet", "CustomerOne", **b))]))
        assert len({f.key for f in C.facts(c, "2025FY", date(2026, 2, 1), "s")}) == 2


def test_存取往返():
    c = C.add_passages(C.parse_annual(SZSE), "x", 2025)
    assert C.from_json(C.to_json(c)) == c
