"""营业收入、营业利润、营业成本、资本开支的取数规则。不依赖其他模块，账本层（ir_agent）与估值层共用。

**为什么不能只排标签优先序**（2026-12-27，用 40 家公司的年报试出来的）：
- 营业收入：沃尔玛、自由港、NextEra 同时报「客户合同收入」和总收入，合同收入漏掉会员费、租赁、套保等收入。
- 营业利润：礼来、GE、埃克森美孚、霍顿房屋不报合并营业利润；迪士尼的 `OperatingIncomeLoss` 是分部合计，
  没有扣总部费用和摊销，比合并口径高 47 亿美元。
- 营业成本：航空、餐饮、电信、公用事业、支付公司按费用性质列报，没有营业成本这一行。
- 资本开支：有的公司用很少见的标签，有的只写进现金流量表的合并行。取不到不等于 0。

做法与 `debt_tags`、`current_investments` 相同：算出来的数写成合成标签，排在标签链里。每一条都按申报日
还原版本，只用当时已披露的值；取自哪里、怎么推算，由 `notes` 说明。
"""

from __future__ import annotations

from datetime import date, timedelta

REVENUE, EBIT, COST, CAPEX = "_RevenueTotal", "_OperatingIncomeDerived", "_CostOfRevenueDerived", "_CapexEstimated"
FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A")

_CONTRACT = ("RevenueFromContractWithCustomerExcludingAssessedTax", "RevenueFromContractWithCustomerIncludingAssessedTax")
_TOTAL = ("Revenues", "RegulatedAndUnregulatedOperatingRevenue")
_REV = (_CONTRACT[0], "Revenues", "RegulatedAndUnregulatedOperatingRevenue", _CONTRACT[1], "SalesRevenueNet")
_COGS = ("CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold", "CostOfServices")
_OI, _CE, _GP = "OperatingIncomeLoss", "CostsAndExpenses", "GrossProfit"
_PRETAX = ("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
           "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments")
_NONOP, _NET_INT, _EQ = "NonoperatingIncomeExpense", "InterestIncomeExpenseNonoperatingNet", "IncomeLossFromEquityMethodInvestments"
_INT = ("InterestExpense", "InterestExpenseDebt", "InterestExpenseNonoperating", "InterestExpenseOperating")
_INV, _OTHER = "InvestmentIncomeInterest", "OtherNonoperatingIncomeExpense"
_RD = ("ResearchAndDevelopmentExpense", "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost",
       "ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost")
_SGA, _SELL, _ADMIN = "SellingGeneralAndAdministrativeExpense", "SellingAndMarketingExpense", "GeneralAndAdministrativeExpense"
# 单独披露的一次性费用：推算营业成本时先拿出来，留在「其他经营费用」里，由第③步判断要不要延续
_ONE_OFF = ("RestructuringCostsAndAssetImpairmentCharges", "RestructuringSettlementAndImpairmentProvisions",
            "RestructuringCharges", "AssetImpairmentCharges", "GoodwillImpairmentLoss",
            "GoodwillAndIntangibleAssetImpairment", "LitigationSettlementExpense")
CAPEX_TAGS = ("PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets",
              "PaymentsToAcquirePropertyPlantAndEquipmentAndIntangibleAssets", "PaymentsForCapitalImprovements",
              "PaymentsToAcquireOtherPropertyPlantAndEquipment", "SegmentExpenditureAdditionToLongLivedAssets")
_PPE = ("PropertyPlantAndEquipmentNet",
        "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization",
        "PropertyPlantAndEquipmentNetExcludingFinanceLeaseRightOfUseAsset")
_DEP = ("Depreciation", "DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
        "DepreciationAndAmortization", "OtherDepreciationAndAmortization")

MATCH = 0.002                      # 两个数算「对得上」的容差：占营收
SEGMENT_GAP = 0.02                 # 营业利润标签比合并口径高出此数（占营收）→ 判为分部合计
KEEP_YEARS = 3                     # 最近几个财年都有真标签，就用真标签
_USED = frozenset({*_REV, *_COGS, _OI, _CE, _GP, *_PRETAX, _NONOP, _NET_INT, _EQ, *_INT, _INV, _OTHER, *_RD, _SGA, _SELL,
                   _ADMIN, *_ONE_OFF, *CAPEX_TAGS, *_DEP})


def _first(v: dict, tags) -> float | None:
    return next((v[t] for t in tags if v.get(t) is not None), None)


def _rows(gaap: dict, tag: str) -> list[dict]:
    return gaap.get(tag, {}).get("units", {}).get("USD", [])


def _annual(start: str, end: str) -> bool:
    return 330 <= (date.fromisoformat(end) - date.fromisoformat(start)).days <= 385


def _revenue(v: dict) -> float | None:
    """同一期同时报了合同收入和总收入时取总收入；有「成本费用合计 + 营业利润」或「毛利 + 营业成本」就拿来核对。"""
    cands = [v[t] for t in _REV if v.get(t) is not None]
    if len(cands) < 2 or max(cands) <= 0:
        return cands[0] if cands else None
    cost = _first(v, _COGS)
    for check in ((v.get(_CE), v.get(_OI)), (v.get(_GP), cost)):
        if None not in check:
            s = sum(check)
            hit = next((c for c in cands if abs(c - s) <= MATCH * abs(s)), None)
            if hit is not None:
                return hit
    contract, total = _first(v, _CONTRACT), max((v[t] for t in _TOTAL if v.get(t) is not None), default=None)
    if contract is None or total is None:
        return cands[0]
    return total if total > contract else contract


def _ebit(v: dict) -> float | None:
    """由税前利润倒推合并营业利润：扣掉营业外合计；没有合计就加回利息、扣掉投资收益。"""
    pretax = _first(v, _PRETAX)
    if pretax is None:
        return None
    if v.get(_NONOP):
        return pretax - v[_NONOP]
    equity = (v.get(_EQ) or 0) if v.get(_PRETAX[0]) is not None else 0      # 第二个标签的名字就写明不含权益法损益
    if v.get(_NET_INT):
        return pretax - v[_NET_INT] - equity
    interest = abs(_first(v, _INT) or 0)                                     # 迪士尼把利息支出报成负数
    # 成本费用合计里已含利息的（埃克森美孚、迪尔），营收 − 合计 = 税前利润，同样要加回利息
    return pretax + interest - (v.get(_INV) or 0) - (v.get(_OTHER) or 0)


def _opex(v: dict) -> tuple[float, float]:
    """（研发 + 销售管理，单独披露的一次性费用）。一次性费用各标签可能重叠，取最大的一个。"""
    sga = v.get(_SGA) or (v.get(_SELL) or 0) + (v.get(_ADMIN) or 0)
    return (_first(v, _RD) or 0) + sga, max([v[t] for t in _ONE_OFF if (v.get(t) or 0) > 0], default=0)


def _states(gaap: dict):
    """逐期（起, 止）逐申报日给出当时已知的各科目值：yield (起, 止, 申报日, 表格, 值表, 本次申报的科目)。"""
    by: dict[tuple[str, str], list[tuple[str, str, float, str]]] = {}
    for t in sorted(_USED & set(gaap)):
        for x in _rows(gaap, t):
            if x.get("start") and x.get("form") in FORMS and x.get("filed"):
                by.setdefault((x["start"], x["end"]), []).append((x["filed"], t, x["val"], x["form"]))
    for (start, end), rows in sorted(by.items()):
        now: dict[str, float] = {}
        for filed in sorted({r[0] for r in rows}):
            fresh = {t: v for d, t, v, _ in rows if d == filed}
            form = next(f for d, _, _, f in rows if d == filed)
            before = dict(now)
            now.update(fresh)
            # 重述后只再报合同收入、且数变了：旧的总收入已不是同一口径，不能再用
            c = _CONTRACT[0]
            if c in fresh and before.get(c) not in (None, fresh[c]):
                for t in _TOTAL:
                    if t not in fresh:
                        now.pop(t, None)
            yield start, end, filed, form, dict(now), fresh


def _emit(rows: dict, start, end, filed, form, val) -> None:
    got = rows.setdefault((start, end), [])
    if val is not None and (not got or got[-1]["val"] != val):
        got.append({"start": start, "end": end, "val": val, "filed": filed, "form": form})


def _node(rows: dict) -> dict:
    return {"units": {"USD": [x for xs in rows.values() for x in xs]}}


def _latest(gaap: dict, tags) -> dict[str, float]:
    """财年口径 {期末: 最新申报值}，靠前的标签优先。"""
    out: dict[str, float] = {}
    for t in reversed(tags):
        best: dict[str, tuple[str, float]] = {}
        for x in _rows(gaap, t):
            if x.get("start") and str(x.get("form", "")).startswith("10-K") and _annual(x["start"], x["end"]):
                if x["end"] not in best or x.get("filed", "") >= best[x["end"]][0]:
                    best[x["end"]] = (x.get("filed", ""), x["val"])
        out.update({e: v for e, (_, v) in best.items()})
    return out


def _segment_total(gaap: dict, ends: list[str]) -> bool:
    """`OperatingIncomeLoss` 是不是分部合计：最近一年比「营收 − 成本费用合计」和倒推值都高出一截。"""
    if not ends:
        return False
    e = ends[-1]
    v = {t: x for t in _USED if (x := _latest(gaap, (t,)).get(e)) is not None}
    rev, derived = _revenue(v), _ebit(v)
    if not rev or v.get(_OI) is None or v.get(_CE) is None or derived is None:
        return False
    return v[_OI] - max(rev - v[_CE], derived) > SEGMENT_GAP * rev


def _capex_estimates(gaap: dict, need: set[str]) -> dict:
    """资本开支 ≈ 固定资产净额的增加 + 当年折旧。只补一个真标签都没有的财年。"""
    ppe: dict[str, dict[str, tuple[str, float]]] = {}
    for t in _PPE:
        for x in _rows(gaap, t):
            if not x.get("start") and x.get("form") in FORMS and x.get("filed"):
                slot = ppe.setdefault(x["end"], {})
                if t not in slot or x["filed"] > slot[t][0]:
                    slot[t] = (x["filed"], x["val"])
    at = lambda e: next((ppe[e][t] for t in _PPE if t in ppe.get(e, {})), None)
    rows: dict = {}
    dep: dict[tuple[str, str], tuple[str, float]] = {}
    for t in reversed(_DEP):
        for x in _rows(gaap, t):
            if x.get("start") and x["end"] in need and str(x.get("form", "")).startswith("10-K") and x.get("filed") \
                    and _annual(x["start"], x["end"]):
                k = (x["start"], x["end"])
                if k not in dep or dep[k][0] <= x["filed"] or t != _DEP[-1]:
                    dep[k] = (x["filed"], x["val"])
    for (start, end), (filed, d) in dep.items():
        open_day = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
        a, b = at(open_day), at(end)
        if a and b:
            _emit(rows, start, end, max(filed, a[0], b[0]), "10-K", max(0.0, b[1] - a[1] + d))
    return rows


def add_income(gaap: dict) -> dict:
    """返回带合成标签的 us-gaap 字典；没有年度营收就原样返回。"""
    annual_rev = _latest(gaap, _REV)
    if not annual_rev or REVENUE in gaap:
        return gaap
    ends = sorted(annual_rev)[-5:]
    recent = ends[-KEEP_YEARS:]
    oi = _latest(gaap, (_OI,))
    segment = _segment_total(gaap, ends)
    need_ebit = segment or not all(e in oi for e in recent)
    cogs = _latest(gaap, _COGS)
    need_cost = not all(e in cogs for e in recent)
    rev_rows, ebit_rows, cost_rows = {}, {}, {}
    for start, end, filed, form, v, _fresh in _states(gaap):
        rev = _revenue(v)
        _emit(rev_rows, start, end, filed, form, rev)
        ebit = _ebit(v) if need_ebit else v.get(_OI)
        if need_ebit:
            _emit(ebit_rows, start, end, filed, form, ebit)
        if need_cost and rev:
            opex, one_off = _opex(v)
            cost = rev - v[_GP] if v.get(_GP) is not None else None if ebit is None else rev - ebit - opex - one_off
            if cost is not None and cost > 0:
                _emit(cost_rows, start, end, filed, form, cost)
    out = {**gaap, REVENUE: _node(rev_rows)}
    for t in _INT:                               # 迪士尼把利息支出报成负数：翻正，否则会被当成利息收入
        vals = [x["val"] for x in _rows(gaap, t)]
        if vals and all(x <= 0 for x in vals) and any(vals):
            out[t] = {"units": {"USD": [{**x, "val": -x["val"]} for x in _rows(gaap, t)]}}
    if any(ebit_rows.values()):
        out.pop(_OI, None)
        out[EBIT] = _node(ebit_rows)
    if any(cost_rows.values()):
        for t in _COGS:
            out.pop(t, None)
        out[COST] = _node(cost_rows)
    have = _latest(gaap, CAPEX_TAGS)
    est = _capex_estimates(gaap, {e for e in ends if e not in have})
    if any(est.values()):
        out[CAPEX] = _node(est)
    return out


def notes_for(gaap: dict, end: str) -> list[str]:
    """`add_income` 之后的字典 → 这一期用了哪些非直接申报的数，一条一句。"""
    mn = lambda x: f"{x / 1e6:,.0f}"
    out = []
    rev, contract = _latest(gaap, (REVENUE,)).get(end), _latest(gaap, _CONTRACT[:1]).get(end)
    if rev is not None and contract is not None and rev > contract:
        out.append(f"营业收入取总收入 {mn(rev)} 百万美元，不取客户合同收入 {mn(contract)} 百万"
                   "（后者不含会员费、租赁、套保等收入）")
    ebit = _latest(gaap, (EBIT,)).get(end)
    if ebit is not None:
        out.append(f"营业利润 {mn(ebit)} 百万美元是推算值：税前利润扣除营业外损益、加回利息"
                   "（公司没有申报合并营业利润，或申报的是各分部合计）")
    if end in _latest(gaap, (COST,)):
        out.append("公司不单列营业成本：营业成本 = 营业收入 − 营业利润 − 研发 − 销售及管理 − 单独披露的一次性费用。"
                   "本报告的「毛利率」因此是扣除全部其余经营成本后的比率，不能与单列营业成本的同行直接比较")
    if end in _latest(gaap, (CAPEX,)):
        out.append(f"资本开支 {mn(_latest(gaap, (CAPEX,))[end])} 百万美元是推算值：固定资产净额的增加加上当年折旧"
                   "（没有取到申报值；有并购、减值或大额处置时会有偏差）")
    return out


def cost_derived(gaap: dict) -> bool:
    return COST in gaap
