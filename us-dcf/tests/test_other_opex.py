"""其他经营费用（一次性与经常性）逐年判断，不再取近三年均值（KO-1223-2，2026-12-23）。不联网。"""
from __future__ import annotations

import copy

import pytest

import us_build as B
import us_calibrate as C
import us_data as D
import us_mc as MC
import us_verify as V
from conftest import load_cal

ITEM, LBL = "其他经营费用率", "其他经营费用 / 营收"
QS = [("2025-01-01", "2025-03-28"), ("2025-03-29", "2025-06-27"), ("2025-06-28", "2025-09-26")]
QC = [("2026-01-01", "2026-04-03"), ("2026-04-04", "2026-07-03"), ("2026-07-04", "2026-10-02")]


def _ko():
    """可口可乐 2025、2026 前三季（百万美元，取自 10-Q；2025 各季为示意拆分，合计与年报一致）。"""
    def rows(prev, cur, fy25):
        out = [dict(start=s, end=e, val=v * 1e6, form="10-Q", filed="2025-11-01") for (s, e), v in zip(QS, prev)]
        out += [dict(start=s, end=e, val=v * 1e6, form="10-Q", filed="2026-10-28") for (s, e), v in zip(QC, cur)]
        out.append(dict(start="2025-01-01", end="2025-12-31", val=fy25 * 1e6, form="10-K", filed="2026-02-20"))
        out.append(dict(start="2024-01-01", end="2024-12-31", val=fy25 * 1e6, form="10-K", filed="2025-02-20"))
        return {"units": {"USD": out}}
    return {"Revenues": rows([11129, 12535, 12455], [12472, 13380, 13380], 47941),
            "CostOfGoodsAndServicesSold": rows([4163, 4714, 4797], [4620, 4965, 4930], 18397),
            "SellingGeneralAndAdministrativeExpense": rows([3234, 3470, 3618], [3472, 3720, 3975], 14521),
            "OperatingIncomeLoss": rows([3659, 4280, 3982], [4359, 4672, 4465], 13762),
            "AssetImpairmentCharges": {"units": {"USD": [
                dict(start="2025-01-01", end="2025-12-31", val=12e6, form="10-K", filed="2026-02-20")]}}}


ENDS = ["2024-12-31", "2025-12-31"]


def test_逐季其他经营费用与已公布合计():
    d = D.other_op_detail(_ko(), ENDS)
    assert [round(q["cost"]) for q in d["quarters"]] == [21, 23, 10]
    assert (d["n"], round(d["rev"]), round(d["cost"]), round(d["ebit"])) == (3, 39232, 54, 13496)
    assert [round(q["cost"]) for q in d["prev_quarters"]] == [73, 71, 58, 1059]      # 第四季 = 全年 − 前三季


def test_点名项目按年列出():
    d = D.other_op_detail(_ko(), ENDS)
    hit = [x for x in d["named"] if "减值" in x["name"]]
    assert hit and hit[0]["hist"] == {"2025-12-31": 12.0}


def test_往年剩余季度利润率之差():
    d = D.other_op_detail(_ko(), ENDS)
    (end, gap), = [x for x in d["rem_hist"] if x[0] == "2025-12-31"]
    assert gap == pytest.approx((13762 - 11921) / (47941 - 36119) - 11921 / 36119, abs=1e-6)


def test_缺经营利润时只给空明细():
    g = _ko(); del g["OperatingIncomeLoss"]
    d = D.other_op_detail(g, ENDS)
    assert d["n"] == 0 and d["quarters"] == []


def test_展开路径带其他经营费用():
    full = V.expand_paths(dict(nj=2, ny=4, growth=[.1, .1], gm=[.5, .5], rd=[0, 0], sga=[.3, .3], capex=[.1, .1],
                               sbc=[0, 0], oth=[.03, .01], tax=[.2, .2], g=.02, steady=dict(gm=.5, rd=0, sga=.3, oth=.005)))
    assert full["oth"] == pytest.approx([.03, .01, .0075, .005])


def _cal(oth=None):
    cal = load_cal()
    ny = 10
    from test_horizon import cal10
    cal = cal10()
    if oth:
        cal["judg"].setdefault("opex_scen", {})[ITEM] = {
            "bear": [oth[0]] * 5, "base": [oth[1]] * 5, "bull": [oth[2]] * 5}
        cal["judg"].setdefault("steady", {})["稳态" + ITEM] = {"bear": oth[0], "base": oth[1], "bull": oth[2]}
    return cal


def _detail(cal, cost):
    it = cal["interim"]
    return dict(n=int(it["k"]), rev=sum(it["q_cur_rev"]), cost=cost, ebit=1.0, quarters=[], prev_quarters=[],
                named=[], rem_hist=[])


@pytest.mark.slow
def test_工作簿验算_首年已公布用实际其余用判断值(tmp_path):
    cal = _cal((.03, .02, .01))
    cal["judg"]["other_op_detail"] = _detail(cal, 100.0)
    f = str(tmp_path / "x.xlsx"); B.build(cal, f)
    fails, dv = V.verify(f, quiet=True)
    assert fails == []
    inp = V.read_inputs(f); rows, _ = V.recompute(inp)
    it = cal["interim"]; rest = it["fy_rev"] - sum(it["q_cur_rev"])
    want = 100.0 + .02 * rest
    r0 = rows[0]
    full = V.expand_paths(inp)
    got = r0["gp"] - r0["rev"] * (full["rd"][0] + full["sga"][0]) - r0["ebit"]
    assert got == pytest.approx(want, rel=1e-4)
    # 第二年起就是判断值
    r1 = rows[1]
    assert (r1["gp"] - r1["ebit"]) / r1["rev"] - full["rd"][1] - full["sga"][1] == pytest.approx(.02)
    assert not any("其他经营损益 / 营收" == k for k in inp["gen"])


@pytest.mark.slow
def test_蒙特卡洛与敏感性用同一条路径(tmp_path):
    cal = _cal((.03, .02, .01)); cal["judg"]["other_op_detail"] = _detail(cal, 100.0)
    f = str(tmp_path / "x.xlsx"); B.build(cal, f)
    MC.run(f, hist=dict(sd_growth=.1, sd_margin=.02, rho=0, rho_n=4, tax_mean=cal["gen"]["tax"],
                        beta_mean=cal["dcf"]["beta"]), quiet=True)        # 内含「关掉随机 = 确定性模型」断言


def test_三档方向_悲观费用高每股低(tmp_path):
    cal = _cal((.05, .02, .0))
    f = str(tmp_path / "x.xlsx"); B.build(cal, f)
    inp = V.read_inputs(f); base = V.recompute(inp)[1]["ps"]
    hi = copy.deepcopy(inp); hi["judged"]["oth"] = [.05] * 5; hi["steady"]["oth"] = .05
    assert V.recompute(hi)[1]["ps"] < base


def test_旧工作簿仍能读回():
    from pathlib import Path
    inp = V.read_inputs(str(Path(__file__).parent / "fixtures" / "AAPL_DCF.xlsx"))
    rows, dv = V.recompute(inp)
    assert dv["ps"] > 0 and "oth" in inp["judged"]


def test_校准给出五年历史_成本为正():
    assert C.other_cost_hist([-.0263, .001]) == [.0263, -.001]
