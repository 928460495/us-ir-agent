"""算法第二版（设计 2026-12-26）：工作簿公式、独立复算、蒙特卡洛三条路径一致，关键规则逐条手算。"""
import copy

import pytest
import us_build
import us_mc
import us_verify as V
from conftest import load_cal


def _cal(ny=10, **bridge):
    cal = load_cal()
    ends = cal["periods"]["annual"]; y0 = int(ends[-1][:4])
    cal["periods"]["proj"] = [f"FY{y0 + i + 1}E" for i in range(ny)]
    J, O, D = cal["judg"], cal["open"], cal["dcf"]
    J["growth"] = [.10, .09, .08, .07, .06] + [.03] * (ny - 5); J["gm"] = [J["gm"][0]] * ny
    J["sbc_path"] = [J["sbc_path"][0]] * ny
    J["opex_scen"] = {"资本开支率": {"bull": [.06] * 5, "base": [.08] * 5, "bear": [.10] * 5},
                      "有效税率": {k: [.16, .16, .17, .17, .18] for k in ("bull", "base", "bear")}}
    J["other_op_detail"] = dict(n=2, rev=200000.0, cost=0.0, rd=18000.0, sga=14000.0, capex=9000.0)
    D["beta_term"] = 1.15; D["ke_adj"] = .003
    O["intan"], O["gw"] = 9000.0, 5000.0
    O["onca"] -= 14000.0
    B = cal["stmts"]["balance"]                               # 三张表的基期列与期初余额同步改
    for col, v in (("商誉", O["gw"]), ("无形资产", O["intan"]), ("其他非流动资产", O["onca"])):
        B.loc[ends[-1], col] = v
    D["bridge"] = dict(dict(end="2026-06-30", years=.75, cash=60000.0, debt=95000.0, mi=300.0, mezz=40.0, note="测试"), **bridge)
    cal["gen"]["ppe_rev"] = .12
    return cal


@pytest.fixture(scope="module", params=[10, 15])
def book(request, tmp_path_factory):
    p = str(tmp_path_factory.mktemp("v2") / f"n{request.param}.xlsx")
    us_build.build(_cal(request.param), p)
    return p


def test_workbook_and_recompute_agree(book):
    assert V.verify(book, quiet=True)[0] == []


@pytest.mark.slow
def test_bull_and_bear_also_agree(tmp_path):
    p = str(tmp_path / "s.xlsx"); us_build.build(_cal(), p)
    vals = {}
    assert V.verify_all_scenarios(p, quiet=True, values=vals) == []
    assert vals["Bull"] > vals["Base"] > vals["Bear"]          # 只有资本开支三档不同


def test_monte_carlo_without_noise_is_the_model(book):
    inp = V.read_inputs(book)
    P = {k: (0.0 if k.startswith("sd_") else v) for k, v in us_mc.defaults({}).items()}
    P["n_paths"] = 2
    assert us_mc.simulate(inp, P)["ps"][0] == pytest.approx(V.recompute(inp)[1]["ps"], rel=1e-10)


def test_paths_reach_the_terminal_values(book):
    inp = V.read_inputs(book); full = V.live_paths(inp); D = inp["dcf"]
    k, d, g = .12, inp["gen"]["折旧率（占期初固定资产净额）"], D["永续增长率 g"]
    assert full["capex"][-1] == pytest.approx(k * (d + g) / (1 + g))
    assert full["tax"][4] == pytest.approx(.18) and full["tax"][-1] == pytest.approx(D["终值所得税率 t_term"])
    assert V.weights(inp)[4] == 0 and V.weights(inp)[-1] == 1


def test_first_year_uses_published_quarters(book):
    inp = V.read_inputs(book); it = inp["it"]
    r1 = V.recompute(inp)[0][0]
    rest = it["fy_rev"] - 200000.0
    assert -r1["capex"] == pytest.approx(9000 + .08 * rest)
    assert r1["rd"] == pytest.approx(18000 + inp["judged"]["rd"][0] * rest)


def test_discounting_by_hand(book):
    inp = V.read_inputs(book); rows, dv = V.recompute(inp)
    w, wt, ny, nj = dv["wacc"], dv["wacc_term"], inp["ny"], 5
    pv, cum = 0.0, 1.0
    for t in range(1, ny + 1):
        y = w if t <= nj else w + (wt - w) * (t - nj) / (ny - nj)
        pv += rows[t - 1]["fcff"] / (cum * (1 + y) ** .5)       # 年中收到：前面各年折满，当年折半年
        cum *= 1 + y
    assert dv["pv"] == pytest.approx(pv)
    assert dv["pvtv"] == pytest.approx(dv["tv"] * (1 + wt) ** .5 / cum)


def test_working_capital_walks_to_target_in_five_years(book):
    inp = V.read_inputs(book); rows, _ = V.recompute(inp); o = inp["o"]
    d0 = o["应收账款"] / o["基期营业收入"] * 365; d5 = inp["gen"]["应收周转天数 DSO"]
    days = [r["ar"] / r["rev"] * 365 for r in rows]
    assert days[0] == pytest.approx(d0 + (d5 - d0) * .2) and days[4:] == pytest.approx([d5] * (inp["ny"] - 4))


def test_amortisation_stops_at_finite_intangibles(book):
    rows, _ = V.recompute(V.read_inputs(book))
    assert sum(r["amt"] for r in rows) <= 9000 + 1e-6 and rows[-1]["gwi"] >= 5000 - 1e-6


def test_bridge_only_takes_out_cash_received_up_to_the_quarter(book):
    inp = V.read_inputs(book); rows, dv = V.recompute(inp)
    w, r, q = dv["wacc"], inp["dcf"]["估值基准日滚动年数"], .75
    assert dv["nd"] == pytest.approx(35000)
    assert dv["ev"] == pytest.approx(dv["ev0"] * (1 + w) ** r - rows[0]["fcff"] * q * (1 + w) ** (r - q / 2))


def test_downgraded_terminal_uses_next_year_profit(book):
    inp = V.read_inputs(book); inp["dcf"]["终值 ROIC 收敛溢价（模式2 用）"] = 0.0
    _, dv = V.recompute(inp)
    assert dv["degrade"] == 1 and dv["tv"] == pytest.approx(dv["nopat"] * (1 + inp["dcf"]["永续增长率 g"]) / dv["wacc_term"])


def test_downgrade_is_continuous_at_the_edge(book):
    """ROIC 刚好高过终值 WACC 时，两种终值应接得上（旧式少乘 1+g，会跳一截）。"""
    inp = V.read_inputs(book); a = copy.deepcopy(inp)
    key = "终值 ROIC 收敛溢价（模式2 用）"
    inp["dcf"][key], a["dcf"][key] = 0.0, 1e-9
    assert V.recompute(inp)[1]["tv"] == pytest.approx(V.recompute(a)[1]["tv"], rel=1e-6)


def test_no_sbc_switch_in_new_books(book):
    from openpyxl import load_workbook
    ws = load_workbook(book)["1_Assumptions"]
    assert not any("SBC 加回" in str(c.value or "") for c in ws["A"])
