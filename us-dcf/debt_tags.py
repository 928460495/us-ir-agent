"""有息负债按组取数。不依赖其他模块，账本层（ir_agent）与估值层共用。

**为什么不能只排标签优先序。** 可口可乐 2024 财年起把长期债务改用「含融资租赁」的标签，两层都不认，
439 亿美元被倒挤进「其他非流动负债」，三表照样平，每股价值多出约 8 美元（2026-12-23）。另一头，
`DebtCurrent` 已含短期借款、`LongTermDebt` 有的公司报合计有的公司报非流动部分，逐个标签相加会重复或漏减。

**做法**：每个期末只选一组口径，写成三个互不重叠的合成科目：长期、一年内到期、短期借款。
融资租赁：公司与债务合并列报时含在内，单列时不加；经营租赁不计。
"""

from __future__ import annotations

LONG, CURRENT, SHORT = "_DebtLongTerm", "_DebtCurrentPortion", "_DebtShortTerm"
FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A")
CARRY_TOL = 0.05                   # 「合计 + 一年内到期」与账面本金相差在此之内，才认作非流动部分

_NC = "LongTermDebtNoncurrent"
_LEASE = "LongTermDebtAndCapitalLeaseObligations"
_LEASE_CUR = "LongTermDebtAndCapitalLeaseObligationsCurrent"
_LTD_CUR = "LongTermDebtCurrent"
_TOTAL = ("LongTermDebt", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities")
_CARRY = "DebtInstrumentCarryingAmount"
_DC = "DebtCurrent"
_ST, _CP, _OTHER_ST = "ShortTermBorrowings", "CommercialPaper", "OtherShortTermBorrowings"
# 最后的退路：只报了某一类非流动债务。它们可能互相包含，取最大的一个，不相加
_SINGLE = ("LongTermNotesPayable", "LongTermNotesAndLoans", "SeniorLongTermNotes", "ConvertibleLongTermNotesPayable",
           "ConvertibleDebtNoncurrent", "LongTermLineOfCredit", "LongTermLoansPayable", "OtherLongTermDebtNoncurrent",
           "SecuredLongTermDebt", "UnsecuredLongTermDebt")

COMPONENTS = frozenset({_NC, _LEASE, _LEASE_CUR, _LTD_CUR, *_TOTAL, _CARRY, _DC, _ST, _CP, _OTHER_ST, *_SINGLE})


def _long_tag(v: dict[str, float]) -> str | None:
    """长期部分用哪个标签：先找有正数的，都没有才认申报的 0。"""
    order = (_NC, _LEASE, *_TOTAL)
    hit = next((t for t in order if v.get(t, 0) > 0), None)
    if hit is None:
        singles = [t for t in _SINGLE if v.get(t, 0) > 0]
        hit = max(singles, key=lambda t: v[t]) if singles else next((t for t in order if t in v), None)
    return hit


def _short(v: dict[str, float]) -> tuple[float | None, list[str]]:
    if _ST in v:
        return v[_ST], [_ST]
    parts = [t for t in (_CP, _OTHER_ST) if t in v]
    return (sum(v[t] for t in parts), parts) if parts else (None, [])


def choose(v: dict[str, float]) -> tuple[dict[str, float], list[str], list[str]]:
    """一个期末的 {标签: 值} → ({合成科目: 值}, 所用标签, 说明)。"""
    out: dict[str, float] = {}
    notes: list[str] = []
    lt = _long_tag(v)
    used = [lt] if lt else []

    # 流动部分
    with_lease = lt == _LEASE or (lt == _TOTAL[1])
    cur_tag = next((t for t in ((_LEASE_CUR, _LTD_CUR) if with_lease else (_LTD_CUR, _LEASE_CUR)) if t in v), None)
    cur = v[cur_tag] if cur_tag else None
    short, short_tags = _short(v)
    if _DC in v:                                   # 流动债务合计，已含短期借款
        total = v[_DC]
        used.append(_DC)
        if cur is not None:
            used.append(cur_tag)
            cur = min(cur, total)
            short = total - cur
        elif short is not None and short <= total:
            used += short_tags
            cur = total - short
        else:
            cur, short = total, None
            if lt in _TOTAL and total > 0:
                notes.append(f"{_DC} 没有拆出短期借款，全部当作一年内到期从 {lt} 里减去；若其中含商业票据，有息负债可能偏低")
    else:
        used += ([cur_tag] if cur_tag else []) + short_tags
    if cur is not None:
        out[CURRENT] = cur
    if short is not None:
        out[SHORT] = short

    # 长期部分
    if lt is not None:
        val = v[lt]
        if lt in _TOTAL and cur:
            carry = v.get(_CARRY)
            if carry and abs(val + cur - carry) < abs(val - carry) and abs(val + cur - carry) <= CARRY_TOL * carry:
                used.append(_CARRY)
                notes.append(f"{lt} 按非流动部分取（加上一年内到期才与债务账面本金对得上），不减一年内到期")
            else:
                if carry:
                    used.append(_CARRY)
                val = max(val - cur, 0)
                notes.append(f"长期债务 = {lt}（合计）− 一年内到期")
        elif lt in _TOTAL:
            notes.append(f"{lt} 推不出一年内到期部分，全部记长期")
        elif lt in _SINGLE:
            notes.append(f"长期债务只有分项标签，取其中最大的 {lt}，可能不全")
        if with_lease:
            notes.append(f"长期债务取 {lt}，公司把融资租赁与债务合并列报，有息负债含融资租赁")
        out[LONG] = val
    return out, used, notes


def _by_end(gaap: dict) -> dict[str, list[tuple[str, str, float, str]]]:
    """期末 → [(申报日, 标签, 值, 表格)]，按申报日升序。"""
    seen: dict[str, list[tuple[str, str, float, str]]] = {}
    for t in sorted(COMPONENTS & set(gaap)):
        for x in gaap[t].get("units", {}).get("USD", []):
            if x.get("start") or x.get("form") not in FORMS or not x.get("filed"):
                continue
            seen.setdefault(x["end"], []).append((x["filed"], t, x["val"], x["form"]))
    return {e: sorted(rows, key=lambda r: r[0]) for e, rows in seen.items()}


def add_debt(gaap: dict) -> dict:
    """返回带三个合成科目的 us-gaap 字典；没有任何债务标签时原样返回（同一对象）。

    按申报日还原版本（同 `current_investments.add_tied`）：逐个申报日看当时已披露的值，结果变了记一条，
    申报日取所用标签的值全部披露的那天，账本的时点守卫照常生效。期末出现在 10-K 里就标 10-K。"""
    rows_out: dict[str, list[dict]] = {LONG: [], CURRENT: [], SHORT: []}
    for end, rows in _by_end(gaap).items():
        form = "10-K" if any(r[3].startswith("10-K") for r in rows) else "10-Q"
        now: dict[str, float] = {}
        since: dict[str, str] = {}
        last: dict[str, float] = {}
        for filed in sorted({r[0] for r in rows}):
            for d, t, v, _ in rows:
                if d == filed and now.get(t) != v:
                    now[t], since[t] = v, filed
            got, used, _ = choose(now)
            day = max((since[t] for t in used), default=filed)
            for tag, v in got.items():
                if last.get(tag) != v:
                    last[tag] = v
                    rows_out[tag].append({"end": end, "val": v, "filed": day, "form": form})
    add = {t: {"units": {"USD": r}} for t, r in rows_out.items() if r}
    return {**gaap, **add} if add else gaap


def notes_for(gaap: dict, end: str) -> list[str]:
    """该期末（最新版本）的口径说明。"""
    now: dict[str, float] = {}
    for _, t, v, _ in _by_end(gaap).get(end, []):
        now[t] = v
    return choose(now)[2]
