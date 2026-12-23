"""估值日滚动：净负债推算到评估日，只减期间实际分红与回购（2026-12-24）。不联网。"""
from __future__ import annotations

import copy

import pytest
from openpyxl import load_workbook

import us_data as D
import us_mc as MC
import us_verify as V
from test_horizon import OPEX, STEADY, _build, cal10


def _dv(tmp_path, name, **dcf):
    cal = copy.deepcopy(cal10(opex_scen=OPEX, steady=STEADY))
    cal["dcf"].update(dcf)
    p = _build(tmp_path, cal, name)
    return p, V.read_inputs(p)


def test_没有分红和利息时_权益按折现率整体滚动(tmp_path):
    _, inp = _dv(tmp_path, "a.xlsx", roll=0.8, paid=0.0)
    inp["gen"]["有息负债利率"] = inp["gen"]["现金收益率"] = 0.0
    dv = V.recompute(inp)[1]
    zero = copy.deepcopy(inp); zero["dcf"]["估值基准日滚动年数"] = 0.0
    d0 = V.recompute(zero)[1]
    assert dv["ev"] - dv["nd"] == pytest.approx(d0["ev"] * (1 + dv["wacc"]) ** 0.8 - d0["nd"])


def test_分红回购一分不多一分不少(tmp_path):
    a = V.recompute(_dv(tmp_path, "a.xlsx", roll=0.8, paid=0.0)[1])[1]
    b = V.recompute(_dv(tmp_path, "b.xlsx", roll=0.8, paid=900.0)[1])[1]
    assert a["gx"] - b["gx"] == pytest.approx(900.0) and b["ev"] == pytest.approx(a["ev"])


def test_工作簿与独立复算_模拟一致(tmp_path):
    p, inp = _dv(tmp_path, "a.xlsx", roll=0.8, paid=900.0)
    fails, dv = V.verify(p, quiet=True)
    assert fails == []
    P = {k: (0.0 if str(k).startswith("sd_") else v) for k, v in MC.defaults({}).items()} | {"n_paths": 1}
    assert float(MC.simulate(inp, P)["ps"][0]) == pytest.approx(dv["ps"], abs=1e-6)


def _q(val, start, end, filed, form="10-Q"):
    return dict(start=start, end=end, val=val * 1e6, form=form, filed=filed)


def test_期间分红回购_取年初至今最新一期():
    g = {"PaymentsOfDividends": {"units": {"USD": [_q(10, "2026-01-01", "2026-03-31", "2026-04-20"),
                                                     _q(31, "2026-01-01", "2026-09-30", "2026-10-20"),
                                                     _q(11, "2026-07-01", "2026-09-30", "2026-10-20")]}},
         "PaymentsForRepurchaseOfCommonStock": {"units": {"USD": [_q(40, "2026-01-01", "2026-09-30", "2026-10-20")]}}}
    v, note = D.paid_since(g, "2025-12-31")
    assert v == 71 and "2026-09-30" in note and "季报之后" in note


def test_期间分红回购_没有季报时为零并写明():
    v, note = D.paid_since({}, "2025-12-31")
    assert v == 0 and "没有取到" in note


def test_核对用的理论倍数用终值折现率(tmp_path):
    p, _ = _dv(tmp_path, "a.xlsx", roll=0.8)
    w = load_workbook(p)["5_DCF"]
    at = {str(w.cell(r, 1).value): r for r in range(1, w.max_row + 1) if w.cell(r, 1).value}
    r = next(v for k, v in at.items() if k.startswith("理论倍数"))
    wt = next(v for k, v in at.items() if k.startswith("终值 WACC"))
    assert f"B{wt}-" in w.cell(r, 2).value


def _g1(**tags):
    return {t: {"units": {"USD": [_q(v, "2026-01-01", e, "2026-10-20") for v, e in vs]}} for t, vs in tags.items()}


def test_期间分红_季中换标签时取最新一期():
    """谷歌 2026 年二季度起改用 PaymentsOfOrdinaryDividends。"""
    v, note = D.paid_since(_g1(PaymentsOfDividends=[(25, "2026-03-31")], PaymentsOfOrdinaryDividends=[(52, "2026-06-30")]),
                           "2025-12-31")
    assert v == 52 and "回购没有取到" in note


def test_期间分红与回购_截止期不同时写明():
    _, note = D.paid_since(_g1(PaymentsOfDividends=[(25, "2026-03-31")],
                               PaymentsForRepurchaseOfCommonStock=[(40, "2026-06-30")]), "2025-12-31")
    assert "截止期不同" in note


def test_期间增发收款从流出里减去():
    """股数取最新，已含新股；收到的钱也要进净负债。"""
    v, note = D.paid_since(_g1(PaymentsOfDividends=[(25, "2026-06-30")],
                               ProceedsFromIssuanceOfCommonStock=[(300, "2026-06-30")]), "2025-12-31")
    assert v == -275 and "增发" in note
