"""旧工作簿（没有「算法版本」一行）的估值日滚动：净负债从年末推算到评估日，只减期间实际分红与回购（2026-12-24）。

2026-12-26 起新工作簿直接取最近一期季报（见 test_v2_rules）；磁盘上的旧工作簿仍按它自己的规则复算。不联网。"""
from __future__ import annotations

import copy

import pytest
from openpyxl import load_workbook

import us_mc as MC
import us_verify as V
from test_horizon import OPEX, STEADY, _build, cal10


def _dv(tmp_path, name, **dcf):
    cal = copy.deepcopy(cal10(opex_scen=OPEX, steady=STEADY))
    cal["dcf"].update(dcf)
    inp = V.read_inputs(_build(tmp_path, cal, name))
    inp["ver"] = 1; inp["dcf"]["期间已付分红与回购"] = dcf.get("paid")
    return inp


def test_没有分红和利息时_权益按折现率整体滚动(tmp_path):
    inp = _dv(tmp_path, "a.xlsx", roll=0.8, paid=0.0)
    inp["gen"]["有息负债利率"] = inp["gen"]["现金收益率"] = 0.0
    dv = V.recompute(inp)[1]
    zero = copy.deepcopy(inp); zero["dcf"]["估值基准日滚动年数"] = 0.0
    d0 = V.recompute(zero)[1]
    assert dv["ev"] - dv["nd"] == pytest.approx(d0["ev"] * (1 + dv["wacc"]) ** 0.8 - d0["nd"])


def test_分红回购一分不多一分不少(tmp_path):
    a = V.recompute(_dv(tmp_path, "a.xlsx", roll=0.8, paid=0.0))[1]
    b = V.recompute(_dv(tmp_path, "b.xlsx", roll=0.8, paid=900.0))[1]
    assert a["gx"] - b["gx"] == pytest.approx(900.0) and b["ev"] == pytest.approx(a["ev"])


def test_旧规则下模拟与复算一致(tmp_path):
    inp = _dv(tmp_path, "a.xlsx", roll=0.8, paid=900.0)
    P = {k: (0.0 if str(k).startswith("sd_") else v) for k, v in MC.defaults({}).items()} | {"n_paths": 1}
    assert float(MC.simulate(inp, P)["ps"][0]) == pytest.approx(V.recompute(inp)[1]["ps"], abs=1e-6)


def test_核对用的理论倍数用终值折现率(tmp_path):
    w = load_workbook(_build(tmp_path, cal10(opex_scen=OPEX, steady=STEADY), "a.xlsx"))["5_DCF"]
    at = {str(w.cell(r, 1).value): r for r in range(1, w.max_row + 1) if w.cell(r, 1).value}
    r = next(v for k, v in at.items() if k.startswith("理论倍数"))
    wt = next(v for k, v in at.items() if k.startswith("终值 WACC"))
    assert f"B{wt}-" in w.cell(r, 2).value

