"""独立检查（2026-12-24）：EV 为负的倍数不进可比；研发进两层对账；季度费用取不全时写明。"""
from decimal import Decimal as D

from ir_agent import dcf_data_us, opex_judg, relval


def test_EV不为正时没有倍数():
    o = relval.PeerObs(code="X", name="x", market_cap=D(1000), net_profit=D(10), np_basis="", equity_parent=D(500),
                       total_equity=D(500), debt=D(0), cash=D(200), ebitda=D(50), roe=None, growth=None, growth_basis="",
                       bs_basis="", flow_basis="", revenue=D(300), investments=D(900))
    m = relval.multiples(o)
    assert m["ev_ebitda"] is None and m["ev_sales"] is None


def test_研发费用进两层对账():
    assert ("income", "研发费用", "rd_expense") in dcf_data_us.CORE


def test_季度取不全时提示词改口():
    assert "只用于剩余季度" in "\n".join(opex_judg.other_op_lines({"other_op_detail": dict(
        n=2, cost=10, rev=100, ebit=20, quarters=[dict(label="Q1", rev=50, cost=5)])}))
    t = "\n".join(opex_judg.other_op_lines({"other_op_detail": dict(n=0, quarters=[])}))
    assert "只用于剩余季度" not in t and "全年" in t
