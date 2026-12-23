"""美股稳态费用率的同业参照（第二批第 5 项）。

同业 = 可比那几家（`r.comps_codes`），财报用行业聚合时已取好、已对齐到本司财年的 `r.peer_statements`，不另取数。
口径与本司相同：销售管理费用合并标签优先，没有才用「销售 + 管理」，只报一项的不算；标准科目没有数据的如实写明，不当作 0
（通用汽车披露研发，但用的是自定义科目，不能说它「未披露」）。
同业多半还没进入稳态，所以只作参照，不是默认值。「其他经营费用率」各家含义不同，不给同业数。"""
from __future__ import annotations

from datetime import date
from statistics import median, quantiles

RD, SGA = "研发费用率", "销售及管理费用率"
ITEMS = (RD, SGA)
MIN_PEERS = 4
YEARS = 3
NO_TAG = "标准科目没有数据（未披露，或用了自定义科目）"


def _cost(get, item: str) -> tuple[float | None, str]:
    """(金额, 取不到的原因)。"""
    if item == RD:
        v = get("rd_expense")
        return v, "" if v is not None else NO_TAG
    if (v := get("sga_expense")) is not None:
        return v, ""
    a, b = get("selling_expense"), get("admin_expense")
    if a is not None and b is not None:
        return a + b, ""
    return None, NO_TAG if a is None and b is None else "只报其中一项"


def _company(st: dict, periods: list[str], as_of: date) -> dict:
    def at(p: str):
        def get(key: str):
            f = st.get((key, p))
            return None if f is None or f.as_of > as_of else float(f.value)
        return get
    rev = [at(p)("revenue") for p in periods]
    out: dict = {"revenue": rev[-1],
                 "growth": round(rev[-1] / rev[-2] - 1, 4) if len(rev) > 1 and rev[-1] is not None and (rev[-2] or 0) > 0
                 else None}
    for item in ITEMS:
        ratios, whys = [], []
        for p, r in zip(periods, rev):
            v, why = _cost(at(p), item)
            if v is not None and r is not None and r > 0:
                ratios.append(round(v / r, 4))
            else:
                ratios.append(None)
                whys.append(why or "没有营收")
        full = len(ratios) == YEARS and None not in ratios
        status = "" if full else (whys[-1] if whys and all(x is None for x in ratios) else "三年数据的年份不足")
        out[item] = {"latest": ratios[-1] if ratios else None,
                     "median3": round(median(ratios), 4) if full else None, "status": status}
    return out


def build(statements: dict, codes: list[str], names: dict, periods: list[str], as_of: date, *,
          target: str = "") -> dict:
    """→ {period, items: {科目: 家数/中位数/四分位}, companies: [各家]}；写进 judg 与 assumptions.json。"""
    periods = list(periods)[-YEARS:]
    companies = [{"code": c, "name": names.get(c) or c, **_company(statements[c], periods, as_of)}
                 for c in dict.fromkeys(codes) if c != target and c in statements]
    items = {}
    for item in ITEMS:
        got = [c[item]["median3"] for c in companies if c[item]["median3"] is not None]
        last = [c[item]["latest"] for c in companies if c[item]["latest"] is not None]
        ok = len(got) >= MIN_PEERS
        q = quantiles(got, n=4, method="inclusive") if ok else (None, None, None)
        items[item] = {"n": len(got), "latest_median": round(median(last), 4) if len(last) >= MIN_PEERS else None,
                       "median3": round(q[1], 4) if ok else None,
                       "q1": round(q[0], 4) if ok else None, "q3": round(q[2], 4) if ok else None}
    return {"period": periods[-1] if periods else "", "items": items, "companies": companies}


def from_result(r, latest: str | None, as_of: date) -> dict:
    """从研究结果里取；可比没取到、没有完整年度时返回空字典（提示词会写明没有同业数）。"""
    codes, st = getattr(r, "comps_codes", None), getattr(r, "peer_statements", None)
    if not codes or not st or not latest:
        return {}
    y = int(latest[:4])
    books = getattr(r, "peer_books", None) or {}
    return build(st, list(codes), {c: getattr(books.get(c), "name", c) for c in codes},
                 [f"{y - i}FY" for i in range(YEARS - 1, -1, -1)], as_of, target=getattr(r, "code", ""))


def _p(x) -> str:
    return "—" if x is None else f"{x:.1%}"


def head(d: dict, item: str) -> str:
    """一个科目的一句话：中位数、四分位、家数；不足 4 家只说家数。"""
    s = (d.get("items") or {}).get(item)
    if not s:
        return ""
    if s["median3"] is None:
        return f"同业只有 {s['n']} 家有三年数据，不足 {MIN_PEERS} 家，不给中位数"
    return (f"同业三年中位数 {_p(s['median3'])}（四分位 {_p(s['q1'])}–{_p(s['q3'])}，{s['n']} 家"
            + (f"；最近一年中位数 {_p(s['latest_median'])}" if s["latest_median"] is not None else "") + "）")


def lines(d: dict) -> list[str]:
    """提示词与核实清单里的同业一段。"""
    if not d or not d.get("companies"):
        return []
    out = ["", "**同业费用率（参照，不是默认值）**：同业多半还没进入稳态，商业模式、规模也不同；"
               "稳态值落在四分位之外时，理由里写一句与同业的差别。"]
    out += [f"  - {item}：{head(d, item)}" for item in ITEMS]
    out.append("  - 其他经营费用率：各家含义不同，不可比，不给同业数。")
    out.append(f"  - 各家（{d['period']}，已对齐到本司财年）：")

    def cell(c: dict, item: str) -> str:
        x = c[item]
        if x["latest"] is None and x["median3"] is None:
            return f"{item} {x['status']}"
        return (f"{item} 最近一年 {_p(x['latest'])}、" + (f"三年中位数 {_p(x['median3'])}" if x["median3"] is not None
                                                     else x["status"]))
    for c in d["companies"]:
        rev = "营收未取到" if c["revenue"] is None else f"营收 {c['revenue'] / 1e6:,.0f} 百万美元"
        g = "" if c["growth"] is None else f"（{c['growth']:+.1%}）"
        out.append(f"    - {c['name']}（{c['code']}）：{rev}{g}；" + "；".join(cell(c, i) for i in ITEMS))
    return out


def outside(a) -> list[str]:
    """稳态中性值在同业四分位之外、理由又没提同业的，交审核者看（不拦）。"""
    items = (getattr(a, "opex_peers", None) or {}).get("items") or {}
    out = []
    for r in a.steady_rows:
        name = r.driver.split(":", 1)[1].removeprefix("稳态")
        s = items.get(name)
        if not s or s["q1"] is None or s["q1"] <= float(r.base) <= s["q3"] or "同业" in (r.note or ""):
            continue
        out.append(f"稳态{name} 中性 {float(r.base):.1%} 在同业四分位 {_p(s['q1'])}–{_p(s['q3'])} 之外，"
                   "理由里没有说明与同业的差别")
    return out
