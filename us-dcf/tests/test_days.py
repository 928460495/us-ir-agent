"""天数差异（第二批第 2 项，仅美股）：由季报起止日期推算，默认只提示；人选了「采用」首年才用调整值。"""
import copy

import pytest
from conftest import load_cal
from openpyxl import load_workbook

import us_build as B
import us_calibrate as C
import us_data as UD
import us_verify as V

KO_PREV = {("2025-01-01", "2025-03-28"): (100, 40), ("2025-03-29", "2025-06-27"): (110, 44),
           ("2025-06-28", "2025-09-26"): (110, 44)}
KO_CUR = {("2026-01-01", "2026-04-03"): (112, 44), ("2026-04-04", "2026-07-03"): (118, 46),
          ("2026-07-04", "2026-10-02"): (117, 46)}
KO_FY = {"2023-12-31": (400, 160), "2024-12-31": (410, 164), "2025-12-31": (432, 172)}


def _g(quarters, annual):
    out = {}
    for tag, j in (("Revenues", 0), ("CostOfRevenue", 1)):
        rows = [dict(start=s, end=e, val=v[j] * 1e6, form="10-Q", filed=e) for (s, e), v in quarters.items()]
        rows += [dict(start=f"{e[:4]}-01-01", end=e, val=v[j] * 1e6, form="10-K", filed=e) for e, v in annual.items()]
        out[tag] = {"units": {"USD": rows}}
    return out


def _ko():
    it, why = C.anchor_interim(UD.interim_block(_g({**KO_PREV, **KO_CUR}, KO_FY), sorted(KO_FY)))
    assert why is None
    return it


# ── 财年截止日 ──
@pytest.mark.parametrize("ends,want", [
    (["2023-12-31", "2024-12-31", "2025-12-31"], "2026-12-31"),
    (["2023-02-28", "2024-02-29", "2025-02-28"], "2026-02-28"),
    (["2024-01-28", "2025-01-26", "2026-01-25"], "2027-01-31"),        # 一月最后一个周日：下一年 53 周
    (["2022-09-24", "2023-09-30", "2024-09-28", "2025-09-27"], "2026-09-26"),
    (["2022-12-02", "2023-12-01", "2024-11-29", "2025-11-28"], "2026-11-27"),   # 最接近 11 月 30 日的周五
    (["2023-12-01", "2024-11-29", "2025-11-28", "2026-11-27"], "2027-12-03"),   # 53 周
    (["2024-03-31", "2025-06-30", "2026-06-30"], None),                # 改过财年
    (["2025-01-26", "2026-01-25"], None),                              # 年份太少，认不出规律
])
def test_下一个财年截止日(ends, want):
    assert UD.next_fy_end(ends) == want


# ── 天数 ──
def test_可口可乐_前三季多六天_第四季少六天():
    d = _ko()["days"]
    assert (d["prev"], d["cur"]) == ([87, 91, 91], [93, 91, 91])
    assert (d["prev_rem"], d["cur_rem"], d["show"]) == (96, 90, True)


def test_调整后的首年_按每天营收外推_写出现在与调整后两个数():
    it = _ko(); d = it["days"]
    fac = (91 / 91) * 90 / 96                                              # 最近一季两年都是 91 天
    assert d["fy_rev"] == pytest.approx(347 + 112 * (1 + (117 / 110 - 1) * 0.9) * fac)
    assert d["growth"] == pytest.approx(d["fy_rev"] / 432 - 1) and d["growth_now"] == pytest.approx(it["fy_rev"] / 432 - 1)
    assert d["growth"] < d["growth_now"]
    assert it["fy_rev"] == pytest.approx(347 + 112 * (1 + (117 / 110 - 1) * 0.9))            # 默认不采用


def test_年初至今同比_只给一个对照数():
    assert _ko()["ytd"]["growth"] == pytest.approx((347 + 112 * 347 / 320) / 432 - 1)


def test_天数差不到四天_不提示():
    q = {**KO_PREV, ("2026-01-01", "2026-03-28"): (112, 44), ("2026-03-29", "2026-06-27"): (118, 46)}
    it, _ = C.anchor_interim(UD.interim_block(_g(q, KO_FY), sorted(KO_FY)))
    assert it["days"]["show"] is False


def test_推不出截止日时没有天数_不影响锚定():
    fy = {"2024-12-31": (410, 164), "2025-12-31": (432, 172)}
    it, why = C.anchor_interim(UD.interim_block(_g({**KO_PREV, **KO_CUR}, fy), sorted(fy)))
    assert why is None and it["days"] is None and it["fy_rev"]


# ── 工作簿与独立复算 ──
def _cal(use):
    cal = load_cal(); it = cal["interim"]
    cal["interim"] = C.anchor_interim({**it, "days_raw": {"prev": [91] * it["n_q"], "cur": [93] + [91] * (it["n_q"] - 1),
                                                         "prev_rem": 91 * (4 - it["n_q"]), "cur_rem": 91 * (4 - it["n_q"]) + 7,
                                                         "fy_end": "2026-09-30"}})[0]
    if use:
        cal["interim"] = C.adopt_days(cal["interim"])
    return cal


def _build(tmp_path, use, name="d.xlsx"):
    p = str(tmp_path / name); B.build(_cal(use), p)
    return p


def _rows(ws):
    return {str(ws.cell(r, 1).value).strip(): r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value}


@pytest.mark.parametrize("use", [False, True])
def test_工作簿开关与独立复算一致(tmp_path, use):
    cal = _cal(use); p = _build(tmp_path, use)
    ws = load_workbook(p)["1_Assumptions"]; m = _rows(ws)
    assert ws.cell(m[B.DAYS_SW], 2).value == int(use)
    it = V.read_inputs(p)["it"]
    want = cal["interim"]["days"]["fy_rev"] if use else cal["interim"]["fy_rev"]
    assert it["fy_rev"] == pytest.approx(want, rel=1e-6) and cal["interim"]["fy_rev"] == pytest.approx(want)
    fails, _ = V.verify(p, quiet=True)
    assert fails == []


def test_不采用时每股与没有这一块时一分不差(tmp_path):
    a = _build(tmp_path, False); cal = _cal(False); cal["interim"]["days"] = None
    b = str(tmp_path / "n.xlsx"); B.build(cal, b)
    assert V.recompute(V.read_inputs(a))[1]["ps"] == V.recompute(V.read_inputs(b))[1]["ps"]


def test_人在工作簿里改开关_复算跟着变(tmp_path):
    p = _build(tmp_path, False); wb = load_workbook(p); ws = wb["1_Assumptions"]
    ws.cell(_rows(ws)[B.DAYS_SW], 2).value = 1; wb.save(p)
    assert V.read_inputs(p)["it"]["fy_rev"] == pytest.approx(_cal(True)["interim"]["fy_rev"], rel=1e-6)
    fails, _ = V.verify(p, quiet=True)
    assert fails == []


def test_没有可采用的天数时_采用不改变任何数():
    it = _ko(); it2 = {**copy.deepcopy(it), "days": None}
    assert C.adopt_days(it2)["fy_rev"] == it["fy_rev"] and C.adopt_days(None) is None
