"""研发费用的软件口径标签只作退路。不依赖其他模块，账本层与估值层共用。

Adobe 的研发只报在软件口径标签上（ADBE-1213）；但别的公司可能两种都报，软件口径只是总额的一部分。两层选标签的
规则不同（一层按期数、一层按优先序），并存时会取到不同的数，所以标准标签在用的年份里先把软件口径去掉。
"""

from __future__ import annotations

STANDARD = ("ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost")
SOFTWARE = "ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost"


def prefer_standard(gaap: dict) -> dict:
    """标准标签首末两期之间的软件口径条目去掉；没有要去的返回原对象。"""
    rows = lambda t: gaap.get(t, {}).get("units", {}).get("USD", [])
    ends = [x["end"] for t in STANDARD for x in rows(t)]
    if not ends or not rows(SOFTWARE):
        return gaap
    lo, hi = min(ends), max(ends)
    keep = [x for x in rows(SOFTWARE) if not lo <= x["end"] <= hi]
    if keep:
        return {**gaap, SOFTWARE: {**gaap[SOFTWARE], "units": {"USD": keep}}}
    return {t: v for t, v in gaap.items() if t != SOFTWARE}
