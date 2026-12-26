"""期初口径：税率、未兑现奖励股、营运资金目标、稳态资本开支、最近季报的权益桥（设计 2026-12-26）。"""
import opening as O
import pandas as pd
import pytest


def _usd(rows):
    return {"units": {"USD": [dict(zip(("start", "end", "val", "form", "filed"), r)) if r[0] else
                              dict(zip(("end", "val", "form", "filed"), r[1:])) for r in rows]}}


def _sh(rows):
    return {"units": {"shares": _usd(rows)["units"]["USD"]}}


def _q(out0, out1, basic, diluted):
    return {"CommonStockSharesOutstanding": _sh([(None, "2026-06-30", out0 * 1e6, "10-Q", "2026-07-20"),
                                                (None, "2026-09-30", out1 * 1e6, "10-Q", "2026-10-20")]),
            "WeightedAverageNumberOfSharesOutstandingBasic":
                _sh([("2026-07-01", "2026-09-30", basic * 1e6, "10-Q", "2026-10-20"),
                     ("2026-01-01", "2026-09-30", basic * .9e6, "10-Q", "2026-10-20")]),
            "WeightedAverageNumberOfDilutedSharesOutstanding":
                _sh([("2026-07-01", "2026-09-30", diluted * 1e6, "10-Q", "2026-10-20")])}


def test_unvested_awards_are_taken_out_and_options_added():
    s = O.share_count(_q(3949, 3953, 3240, 3541), 3952.8)
    assert s["unvested"] == pytest.approx(713) and s["dilution"] == pytest.approx(301)
    assert s["shares"] == pytest.approx(3952.8 - 713 + 301)


def test_shares_issued_during_the_quarter_are_not_unvested():
    s = O.share_count(_q(1000, 1200, 1100, 1110), 1200)      # 并购增发：期初没有差额
    assert s["unvested"] == 0 and s["dilution"] == pytest.approx(10)


def test_ordinary_company_keeps_cover_shares():
    s = O.share_count(_q(14609, 14532.3, 14600, 14660), 14532.2)
    assert s["unvested"] == 0 and s["shares"] == pytest.approx(14532.2 + 60)
    assert O.share_count({}, 100.0)["shares"] == 100.0


def test_treasury_shares_in_issued_count_are_not_unvested():
    g = _q(1, 1, 4303, 4314)                                  # 只报已发行股数，含库存股（可口可乐）
    g["CommonStockSharesIssued"] = _sh([(None, e, 7040e6, "10-Q", e) for e in ("2026-06-30", "2026-09-30")])
    del g["CommonStockSharesOutstanding"]
    s = O.share_count(g, 4302)
    assert s["unvested"] == 0 and s["dilution"] == pytest.approx(11)


def _inc(pretax, tax, net):
    return pd.DataFrame({"税前利润": pretax, "所得税": tax, "净利润": net}, index=["2023", "2024", "2025"])


def test_tax_rate_uses_median_and_leaves_out_equity_income():
    # 权益法收益含在税前利润里（税前 − 税 = 净利润）：分母先减掉
    inc = _inc([110, 110, 110], [20, 20, 60], [90, 90, 50])
    h = O.tax_history(inc, {"2023": 10, "2024": 10, "2025": 10})
    assert h == pytest.approx([.2, .2, .6])
    assert O.tax_rate(h)[0] == pytest.approx(.2)
    # 权益法收益列在税后：税前利润里没有它，不减
    assert O.tax_history(_inc([100] * 3, [20] * 3, [90] * 3), {"2023": 10, "2024": 10, "2025": 10}) == pytest.approx([.2] * 3)


def test_tax_rate_prefers_this_year_unless_far_off():
    assert O.tax_rate([.2, .2, .2], ytd=.23)[0] == pytest.approx(.23)
    v, note = O.tax_rate([.2, .2, .2], ytd=.36)              # 一次性税款
    assert v == pytest.approx(.2) and "36.0%" in note
    assert O.tax_rate([])[0] == .21


def test_working_capital_target():
    assert O.wc_target([]) == 0                               # 没有这个科目：0，不填备用天数
    assert O.wc_target([40, 44, 42]) == pytest.approx(42)
    assert O.wc_target([30, 40, 50, 70]) == 70                # 四年同向且离均值超过一成
    assert O.wc_target([50, 51, 52, 53]) == pytest.approx(52)


def test_steady_capex_keeps_fixed_assets_in_line_with_revenue():
    k, d, g = .5, .1, .025
    c = O.steady_capex(k, d, g)
    ppe, rev = 50.0, 100.0                                    # 走一年：固定资产/营收应不变
    rev1 = rev * (1 + g); ppe1 = ppe * (1 - d) + c * rev1
    assert ppe1 / rev1 == pytest.approx(k)


def _bal(e, form, cash, ltd, **kw):
    tags = {"CashAndCashEquivalentsAtCarryingValue": cash, "LongTermDebtNoncurrent": ltd, "Assets": 1000,
            "AssetsCurrent": 400, "Liabilities": 500, "LiabilitiesCurrent": 200, "StockholdersEquity": 500, **kw}
    return {t: [(None, e, v * 1e6, form, e)] for t, v in tags.items()}


def _facts(*bals):
    out = {}
    for b in bals:
        for t, rows in b.items():
            out.setdefault(t, []).extend(rows)
    return {t: _usd(r) for t, r in out.items()}


def test_bridge_uses_latest_quarter_and_falls_back_per_item():
    annual = dict(cash=100.0, debt=300.0, mi=7.0, mezz=0.0, nonop=20.0)
    g = _facts(_bal("2025-12-31", "10-K", 100, 300), _bal("2026-03-31", "10-Q", 90, 280), _bal("2026-09-30", "10-Q", 150, 250))
    b = O.bridge(g, "2025-12-31", annual)
    assert b["end"] == "2026-09-30" and b["years"] == pytest.approx(273 / 365, abs=1e-3)
    assert b["cash"] == pytest.approx(150) and b["debt"] == pytest.approx(250)
    assert b["mi"] == 7.0 and "少数股东权益" in b["note"]        # 季报没有这一项：沿用年报并写明


def test_bridge_without_quarter_is_the_annual_report():
    annual = dict(cash=100.0, debt=300.0, mi=0.0, mezz=0.0, nonop=20.0)
    b = O.bridge(_facts(_bal("2025-12-31", "10-K", 100, 300)), "2025-12-31", annual)
    assert b["years"] == 0 and b["debt"] == 300.0 and b["end"] == "2025-12-31"


def test_bridge_keeps_annual_market_value_of_associates():
    annual = dict(cash=100.0, sti=0.0, debt=300.0, mi=0.0, mezz=0.0, nonop=34.0, uplift=14.0)
    g = _facts(_bal("2025-12-31", "10-K", 100, 300), _bal("2026-09-30", "10-Q", 100, 300, EquityMethodInvestments=21))
    b = O.bridge(g, "2025-12-31", annual)
    assert b["nonop"] == pytest.approx(35) and "高出账面" in b["note"] and "uplift" not in b
