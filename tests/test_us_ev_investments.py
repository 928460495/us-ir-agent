"""美股可比：EV 减去短期投资与权益法持股，换算每股时加回；A 股口径不变（2026-12-23）。"""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal as D

import pytest

from ir_agent import relval, relval_data
from ir_agent.sources import edgar_facts
from ir_agent.operators import ratios
from tests.test_relval_us import obs
from tests.test_us_ebit import AS_OF, _BS, ledger


def test_EV减投资_每股加回_往返一致():
    t = obs(ebitda=D(100), revenue=D(400)); u = replace(t, investments=D(50))
    assert relval._ev(t) - relval._ev(u) == 50
    for k in ("ev_ebitda", "ev_sales"):
        assert relval.implied_price(k, D(3), u, D(10)) - relval.implied_price(k, D(3), t, D(10)) == 5
        assert relval.implied_price(k, relval.multiples(u)[k], u, D(10)) == u.market_cap / 10


def test_账本取数映射含权益法合成科目():
    assert "equity_method_value" in edgar_facts._INSTANT
    assert {"EquityMethodInvestments", "EquityMethodInvestmentQuotedMarketValue"} <= edgar_facts.MAPPED_TAGS


@pytest.mark.parametrize("code,want", [("KO", D(70)), ("600519", D(0))])
def test_只有美股把短期投资与权益法持股计入(code, want):
    led = ledger("USD" if code == "KO" else "CNY", interest_expense_fe=0, trading_finasset=30,
                 equity_method_value=40, **_BS)
    o = relval_data.obs_from_ledger(code, code, led, "2025FY", AS_OF, D(1000))
    assert o.investments == want
    assert ratios.compute(led, "2025FY", AS_OF).facts["ev_ebitda"].value == (1000 - want) / D(130)


def test_工作簿每股公式含投资(tmp_path):
    from ir_agent.relval_sheet import EV_FORMULA
    assert "+{inv}" in EV_FORMULA["ev_ebitda"] and "+{inv}" in EV_FORMULA["ev_sales"]


def test_非上市股权也从可比EV里减去():
    led = ledger("USD", interest_expense_fe=0, trading_finasset=30, private_equity_value=25, **_BS)
    assert relval_data.obs_from_ledger("KO", "KO", led, "2025FY", AS_OF, D(1000)).investments == D(55)
    assert ratios.compute(led, "2025FY", AS_OF).facts["ev_ebitda"].value == D(945) / D(130)


def test_账本取数映射含非上市股权():
    assert edgar_facts._INSTANT["private_equity_value"] == ("EquitySecuritiesWithoutReadilyDeterminableFairValueAmount",)


def test_同业裁剪快照换了缓存名_旧快照没有新科目():
    import inspect

    from ir_agent.sources import us_peers
    assert us_peers.FACTS_CACHE != "sec_companyfacts" and "FACTS_CACHE" in inspect.getsource(us_peers._one)
