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
INCOME, INCLUDED_IN = "IncomeLossFromEquityMethodInvestments", "LongTermInvestments"
COMPONENTS = frozenset({BOOK, QUOTED})
FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A")
IN_EBIT_TOL = 0.10                 # 其他经营损益与权益法收益相差不超过一成，视为已在经营利润里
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
        ends = set()
        for d, end, t, v, _ in rows:
            if d == filed:
                now.setdefault(end, {})[t] = v
                ends.add(end)
        for end in sorted(ends):
            v, _ = _choose(now[end].get(BOOK, 0.0), now[end].get(QUOTED, 0.0))
            if v > 0 and last.get(end) != v:
                last[end] = v
                out.append(dict(end=end, val=v, filed=filed, form="10-K" if end in annual else "10-Q"))
    return {**gaap, TAG: {"units": {"USD": out}}} if out else gaap


def _income(gaap: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for x in sorted(gaap.get(INCOME, {}).get("units", {}).get("USD", []), key=lambda r: r.get("filed", "")):
        if x.get("start") and x.get("form", "").startswith("10-K") and \
                350 <= (date.fromisoformat(x["end"]) - date.fromisoformat(x["start"])).days <= 380:
            out[x["end"]] = x["val"] / 1e6
    return out


def _in_ebit(gaap: dict, inc, ends: list[str]) -> bool:
    """权益法收益是否已含在经营利润里：其他经营损益（经营利润 − 毛利 + 研发 + 销售管理）与它连续相近。"""
    got = _income(gaap)
    z = lambda c, e: float(inc.loc[e, c]) if c in inc.columns and inc.loc[e, c] == inc.loc[e, c] else 0.0
    hit = 0
    for e in ends:
        x = got.get(e)
        if not x or e not in inc.index:
            continue
        sga = z("销售及管理费用", e) or z("销售费用", e) + z("管理费用", e)
        other = z("经营利润", e) - (z("营业收入", e) - z("营业成本", e) - z("研发费用", e) - sga)
        hit += abs(other - x) <= IN_EBIT_TOL * abs(x)
    return hit >= IN_EBIT_YEARS


def reclass(gaap: dict, bal, inc, ends: list[str]) -> dict:
    """把账面从倒挤的「其他非流动资产」移到「长期投资」（资产合计不变，投入资本随之不含它）。就地改 `bal`。

    返回 {value, book, uplift, note}：`uplift` = 计价 − 账面，权益桥在长期投资之外另加的部分。"""
    last = ends[-1]
    v, note = value(gaap, last)
    if v <= 0:
        return {}
    book = _at(gaap, BOOK, last) / 1e6
    if _in_ebit(gaap, inc, ends):
        return dict(value=v, book=book, uplift=0.0,
                    note="权益法收益已在经营利润里，现金流已含它的价值，不再另加")
    for e in ends:
        b = _at(gaap, BOOK, e) / 1e6
        if b <= 0:
            continue
        if _at(gaap, INCLUDED_IN, e) / 1e6 >= b:         # LongTermInvestments 是合计，已含权益法持股
            continue
        z = lambda c: float(bal.loc[e, c]) if c in bal.columns and bal.loc[e, c] == bal.loc[e, c] else 0.0
        if z("其他非流动资产") < b:
            if e == last:
                return dict(value=v, book=book, uplift=v, note=note + "；账面不在其他非流动资产里，未移出投入资本")
            continue
        if "长期投资" not in bal.columns:
            bal["长期投资"] = 0.0
        bal.loc[e, "长期投资"] = z("长期投资") + b
        bal.loc[e, "其他非流动资产"] = z("其他非流动资产") - b
    return dict(value=v, book=book, uplift=v - book, note=note)
