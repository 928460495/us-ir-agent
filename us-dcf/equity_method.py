"""权益法（联营、合营）持股的计价：有市价的按市价，其余按账面。不依赖其他模块，账本与估值层共用。

**为什么**：可口可乐的联营持股账面 202 亿、其中上市部分市值 343 亿美元，此前混在倒挤的「其他非流动资产」里，
估值里等于 0；收益又不在经营利润里，两头都没算（KO-1223-2，2026-12-23）。

**不重复计**：公司只披露上市部分的市值合计，不披露这部分对应的账面。市值 + 全部账面会把上市部分算两遍，所以取
「上市部分市值」与「全部账面」中较大的一个，非上市部分因此可能少算，写进说明。市值必须与资产负债表同一天。
变现税与控制权折价没有建模。
"""

from __future__ import annotations

from datetime import date

TAG = "_EquityMethodValue"
BOOK, QUOTED = "EquityMethodInvestments", "EquityMethodInvestmentQuotedMarketValue"
INCOME = "IncomeLossFromEquityMethodInvestments"
INCLUDED_IN = ("LongTermInvestments", "OtherLongTermInvestments")     # 长期投资的合计标签（谷歌用后者）
PRIVATE = "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount"      # 非上市股权（见 private_equity）
COMPONENTS = frozenset({BOOK, QUOTED})
FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A")
IN_EBIT_TOL = 0.10                 # 相差不超过权益法收益的一成，视为相等
IN_EBIT_YEARS = 2


def _at(gaap: dict, tag: str, end: str) -> float:
    """期末余额，取最近一次申报；没有为 0。单位与 companyfacts 相同（美元）。"""
    xs = [x for x in gaap.get(tag, {}).get("units", {}).get("USD", [])
          if not x.get("start") and x.get("end") == end and x.get("form") in FORMS]
    return max(xs, key=lambda x: x.get("filed", ""))["val"] if xs else 0.0


def _choose(book: float, quoted: float) -> tuple[float, str]:
    if quoted <= 0:
        return (book, "没有同日市值，按账面计") if book > 0 else (0.0, "")
    if quoted >= book:
        return quoted, "按上市部分市值计；上市部分的账面没有披露，非上市部分未加，避免重复计算"
    return book, "上市部分市值小于全部账面，按账面计（上市部分的账面没有披露）"


def value(gaap: dict, end: str) -> tuple[float, str]:
    """(计价, 说明)，百万美元。"""
    v, note = _choose(_at(gaap, BOOK, end), _at(gaap, QUOTED, end))
    return v / 1e6, note


def add_value(gaap: dict) -> dict:
    """加一个合成科目 `TAG`（美元），按申报日还原版本：市值晚于账面披露时，先记账面。没有持股原样返回。"""
    rows = sorted((x["filed"], x["end"], t, x["val"], x["form"]) for t in (BOOK, QUOTED)
                  for x in gaap.get(t, {}).get("units", {}).get("USD", [])
                  if not x.get("start") and x.get("form") in FORMS and x.get("filed"))
    now: dict[str, dict[str, float]] = {}
    annual = {end for _, end, _, _, form in rows if form.startswith("10-K")}
    out, last = [], {}
    for filed in sorted({r[0] for r in rows}):
        ends, inside = set(), in_ebit(gaap, filed)
        for d, end, t, v, _ in rows:
            if d == filed:
                now.setdefault(end, {})[t] = v
                ends.add(end)
        for end in sorted(ends):
            v, _ = _choose(now[end].get(BOOK, 0.0), now[end].get(QUOTED, 0.0))
            if inside:                           # 收益已在 EBITDA 里，EV 不能再减它
                v = 0.0
            if last.get(end, 0.0) != v:
                last[end] = v
                out.append(dict(end=end, val=v, filed=filed, form="10-K" if end in annual else "10-Q"))
    return {**gaap, TAG: {"units": {"USD": out}}} if out else gaap


# 判断权益法收益在不在经营利润里用的科目（与 us_data.TAGS_IS 的首选标签一致）
_PRETAX = ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",)
_EBIT, _OTHER = ("OperatingIncomeLoss",), ("OtherNonoperatingIncomeExpense",)
_INT, _INT_INCOME = ("InterestExpense", "InterestExpenseDebt", "InterestExpenseNonoperating"), ("InvestmentIncomeInterest",)
_REV = ("_RevenueTotal", "RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues",
        "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet")
_COGS = ("CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold", "CostOfServices")
_RD = ("ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost",
       "ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost")
_SGA, _SELL, _ADMIN = (("SellingGeneralAndAdministrativeExpense",), ("SellingAndMarketingExpense",),
                       ("GeneralAndAdministrativeExpense",))


def _annual(gaap: dict, tags: tuple[str, ...], upto: str) -> dict[str, float]:
    """{期末: 全年数}，只用 `upto` 当天及以前申报的；逐期取排在前面的标签。"""
    out: dict[str, float] = {}
    for t in reversed(tags):
        for x in sorted(gaap.get(t, {}).get("units", {}).get("USD", []), key=lambda r: r.get("filed", "")):
            if x.get("start") and x.get("form", "").startswith("10-K") and x.get("filed", "") <= upto and \
                    350 <= (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days <= 380:
                out[x["end"]] = x["val"] / 1e6
    return out


def in_ebit(gaap: dict, upto: str = "9999") -> bool | None:
    """权益法收益是否已含在经营利润里。近五年逐年看，至少两年一致才算；核对不出为 None。

    先用税前利润核对：税前利润 − 经营利润 − 利息收支 − 其他营业外，剩下的若等于权益法收益，它就在经营利润之外；
    剩下约为 0，就已在里面。缺税前利润或营业外科目时，看其他经营损益是否恰好等于它（同时有重组等项目会认不出）。"""
    f = lambda tags: _annual(gaap, tags, upto)
    income, ebit, pretax, other = f((INCOME,)), f(_EBIT), f(_PRETAX), f(_OTHER)
    if not income:
        return None
    interest, received, rev, cogs, rd, sga, sell, admin = map(f, (_INT, _INT_INCOME, _REV, _COGS, _RD, _SGA, _SELL, _ADMIN))
    inside = outside = 0
    for e in sorted(income)[-5:]:
        x = income[e]
        if not x or e not in ebit:
            continue
        near = lambda v: abs(v) <= IN_EBIT_TOL * abs(x)
        if e in pretax and e in other and e in interest:
            left = pretax[e] - ebit[e] - received.get(e, 0) + interest[e] - other[e]
            if near(left - x):
                outside += 1
                continue
            if near(left):
                inside += 1
                continue
        if e in rev and e in cogs:
            fees = rd.get(e, 0) + (sga.get(e) or sell.get(e, 0) + admin.get(e, 0))
            inside += near(ebit[e] - (rev[e] - cogs[e] - fees) - x)
    if max(inside, outside) < IN_EBIT_YEARS:
        return None
    return inside > outside


def total_in(gaap: dict, end: str, lti: float, extra: float = 0.0) -> float:
    """「长期投资」取的若是合计标签，返回那个合计（百万美元）；取的是只含有价证券的标签（苹果）时返回 0。
    `extra`：已另外移进「长期投资」的数，比对时先扣掉。"""
    for t in INCLUDED_IN:
        v = _at(gaap, t, end) / 1e6
        if v > 0 and min(abs(lti - v), abs(lti - extra - v)) < 1:
            return v
    return 0.0


def reclass(gaap: dict, bal, ends: list[str]) -> dict:
    """把账面从倒挤的「其他非流动资产」移到「长期投资」（资产合计不变，投入资本随之不含它）。就地改 `bal`。

    返回 {value, book, uplift, note}：`uplift` = 计价 − 账面，权益桥在长期投资之外另加的部分。"""
    last = ends[-1]
    v, note = value(gaap, last)
    if v <= 0:
        return {}
    book = _at(gaap, BOOK, last) / 1e6
    inside = in_ebit(gaap)
    if inside:
        return dict(value=v, book=book, uplift=0.0,
                    note="权益法收益已在经营利润里，现金流已含它的价值，不再另加")
    if inside is None and _annual(gaap, (INCOME,), "9999"):
        note += "；核对不出权益法收益在不在经营利润里，按不在处理"
    for e in ends:
        b = _at(gaap, BOOK, e) / 1e6
        if b <= 0:
            continue
        z = lambda c: float(bal.loc[e, c]) if c in bal.columns and bal.loc[e, c] == bal.loc[e, c] else 0.0
        if total_in(gaap, e, z("长期投资")) >= b:         # 长期投资取的是合计标签，已含权益法持股
            continue
        if z("其他非流动资产") < b:
            if e == last:
                return dict(value=v, book=book, uplift=v, note=note + "；账面不在其他非流动资产里，未移出投入资本")
            continue
        if "长期投资" not in bal.columns:
            bal["长期投资"] = 0.0
        bal.loc[e, "长期投资"] = z("长期投资") + b
        bal.loc[e, "其他非流动资产"] = z("其他非流动资产") - b
    return dict(value=v, book=book, uplift=v - book, note=note)
