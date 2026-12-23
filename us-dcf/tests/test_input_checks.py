"""出每股价值之前的输入检查（KO-1223-2 债务漏取，2026-12-23）。不联网；金额百万美元。"""
from __future__ import annotations

import input_checks as IC


def _y(ltd, oncl, assets, debt=None, interest=None):
    return dict(ltd=ltd, oncl=oncl, assets=assets, debt=debt if debt is not None else (ltd or 0), interest=interest)


KO = {"2023-12-31": _y(35547, 11105, 97703, 41716, 1527),
      "2024-12-31": _y(None, 48928, 100549, 1139, 1656),
      "2025-12-31": _y(None, 49260, 104000, 1495, 1654)}


def test_可口可乐原来的输入会被拦下_两条理由():
    got = IC.check(KO)
    assert len(got) == 2
    assert "长期债务" in got[0] and "2023-12-31" in got[0] and "35,547" in got[0]
    assert "利率" in got[1]


def test_补上债务后放行():
    ok = {**KO, "2025-12-31": _y(42119, 5319, 104000, 45492, 1654), "2024-12-31": _y(42375, 6553, 100549, 44522, 1656)}
    assert IC.check(ok) == []


def test_英伟达真实增长不误伤():
    assert IC.check({"2025-01-26": _y(8463, 5764, 111601, 8463, 247),
                     "2026-01-25": _y(7469, 9878, 206800, 8468, 259)}) == []


def test_真的还清了债务_其他负债没有跳():
    assert IC.check({"2024-12-31": _y(565, 200, 2262, interest=10), "2025-12-31": _y(None, 208, 2546)}) == []


def test_随资产同比增长的部分不算跳变():
    # 资产翻三倍、其他非流动负债同步翻三倍，旧债很小
    assert IC.check({"2023-06-30": _y(120, 2700, 9800), "2025-06-30": _y(None, 8098, 29945)}) == []


def test_有利息没债务():
    got = IC.check({"2024-12-31": _y(None, 500, 8800, 0, 190), "2025-12-31": _y(None, 500, 8818, 0, 204)})
    assert len(got) == 1 and "有息负债为 0" in got[0]


def test_利息很小时不拦():
    assert IC.check({"2024-12-31": _y(None, 5, 4400, 0, .8), "2025-12-31": _y(None, 5, 4415, 0, .8)}) == []


def test_利率按期初期末平均债务算_年内发债还债不误伤():
    assert IC.check({"2024-12-31": _y(5, 5, 947, 5, 1), "2025-12-31": _y(942, 5, 2600, 947, 27)}) == []


def test_没有利息数据时不查利率():
    assert IC.check({"2024-12-31": _y(100, 5, 500), "2025-12-31": _y(100, 5, 500)}) == []


def test_零息可转债不拦_债务占比小也不查低端():
    assert IC.check({"2024-12-31": _y(1296, 5, 1840, 1296, 9.2), "2025-12-31": _y(1296, 5, 1840, 1296, 9.2)}) == []
    assert IC.check({"2024-12-31": _y(10, 5, 1840, 10, .001), "2025-12-31": _y(10, 5, 1840, 10, .001)}) == []


# ── 首年剩余季度 ──
PAST = [("2022-12-31", -.064), ("2023-12-31", -.049), ("2024-12-31", .03), ("2025-12-31", -.174)]


def test_首年剩余季度利润率不可能时给理由():
    # 可口可乐：全年 13,878 − 已公布 13,496 = 382，剩一季营收 12,841，利润率 3.0%，已公布 34.4%
    why = IC.year1_remainder(fy_rev=52073, fy_ebit=13878, ytd_rev=39232, ytd_ebit=13496, past=PAST)
    assert "3.0%" in why and "34.4%" in why


def test_首年剩余季度合理时放行():
    assert IC.year1_remainder(fy_rev=52073, fy_ebit=17000, ytd_rev=39232, ytd_ebit=13496, past=PAST) == ""
    # 英伟达：余下 70.7% 对已公布 66.3%
    assert IC.year1_remainder(fy_rev=429039, fy_ebit=290472, ytd_rev=293680, ytd_ebit=194791, past=[]) == ""


def test_本公司历来第四季就差很多时放行():
    assert IC.year1_remainder(fy_rev=100, fy_ebit=10, ytd_rev=70, ytd_ebit=20, past=[("a", -.6), ("b", -.55)]) == ""


def test_没有已公布经营利润时不查():
    assert IC.year1_remainder(fy_rev=100, fy_ebit=10, ytd_rev=70, ytd_ebit=None, past=[]) == ""
