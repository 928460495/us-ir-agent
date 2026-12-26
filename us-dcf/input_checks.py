"""出每股价值之前的输入检查：输入有疑点就给理由，由上层拒绝出值。纯函数，金额百万美元。

为什么需要：资产负债表的「其他」是倒挤项，债务漏取时三表照样平（KO 2026-12-23）。平衡校验查不出，
要靠「上一年还有、今年没了、其他负债同时跳」「有利息没债务」这类跨科目的矛盾。
界限由已存的公司报表定，误报数见 docs/superpowers/plans/2026-12-23-valuation-inputs-plan.md。
"""

from __future__ import annotations

VANISH_ASSETS = 0.03               # 消失的长期债务至少占当年总资产
VANISH_JUMP = 0.80                 # 其他非流动负债超出随资产增长的部分，至少是消失债务的比例
ZERO_DEBT_INTEREST = 0.003         # 有息负债为 0 时，利息占总资产达到此数就不合理
ZERO_DEBT_MIN = 5.0                # …且利息至少五百万美元
RATE_HI, RATE_LO = 0.18, 0.001     # 利息 ÷ 期初期末平均债务
USED_RATE_HI = 0.20
RATE_LO_MIN_DEBT = 0.02            # 债务占总资产达到此数才查低端
REMAINDER_PP = 0.25                # 剩余季度与已公布季度的利润率之差
REMAINDER_HIST_PP = 0.10           # …且超出本公司往年同一差值的范围


def check(by_end: dict[str, dict]) -> list[str]:
    """{期末: {ltd, oncl, assets, debt, interest}} → 拒绝出值的理由；没有疑点为空。
    `ltd` / `interest` 取不到为 None；`debt` 是三项有息负债合计；`reported`：债务标签申报过（可以是 0）。"""
    ends = sorted(by_end)
    if not ends:
        return []
    last = by_end[ends[-1]]
    assets = last.get("assets") or 0
    out = []
    had = [e for e in ends[:-1] if (by_end[e].get("ltd") or 0) > 0]
    if had and not last.get("ltd") and assets > 0:
        h = by_end[had[-1]]
        if h.get("assets") and h["ltd"] >= VANISH_ASSETS * h["assets"]:
            grown = (h.get("oncl") or 0) * max(1.0, assets / h["assets"])
            jump = (last.get("oncl") or 0) - grown
            if jump >= VANISH_JUMP * h["ltd"]:
                out.append(f"长期债务 {had[-1]} 有 {h['ltd']:,.0f} 百万美元，最新年报 {ends[-1]} 取不到，"
                           f"同时其他非流动负债多出 {jump:,.0f} 百万 —— 多半是公司换了债务标签，没取到")
    interest, debt = last.get("interest"), last.get("debt") or 0
    if interest and interest > 0 and assets > 0:
        prev = (by_end[ends[-2]].get("debt") or 0) if len(ends) >= 2 else debt
        avg = (debt + prev) / 2
        # 申报为 0 而上年有债务，是当年还清（Skyworks 2026）：照样用平均债务算利率
        if debt <= 0 and not (prev > 0 and last.get("reported")):
            if interest >= ZERO_DEBT_INTEREST * assets and interest >= ZERO_DEBT_MIN:
                out.append(f"有息负债为 0，但全年利息支出 {interest:,.0f} 百万美元 —— 债务没取到")
        elif interest / avg > RATE_HI and interest >= ZERO_DEBT_MIN:
            out.append(f"利息支出 {interest:,.0f} 百万 ÷ 平均有息负债 {avg:,.0f} 百万，隐含利率 {interest / avg:.1%}，"
                       f"高于 {RATE_HI:.0%} —— 有息负债多半取少了")
        elif interest / avg < RATE_LO and debt >= RATE_LO_MIN_DEBT * assets:
            out.append(f"利息支出 {interest:,.1f} 百万 ÷ 平均有息负债 {avg:,.0f} 百万，隐含利率 {interest / avg:.2%}，"
                       f"低于 {RATE_LO:.1%} —— 利息或债务的口径不对")
    return out


def used_rate(rate: float) -> list[str]:
    """模型真正用的有息负债利率。毛额利息取不到时会退到净额标签，上面的检查看不到它。"""
    return ([f"模型用的有息负债利率为 {rate:.1%}，高于 {USED_RATE_HI:.0%} —— 有息负债多半取少了"]
            if rate > USED_RATE_HI else [])


def year1_remainder(*, fy_rev: float, fy_ebit: float, ytd_rev: float, ytd_ebit: float | None,
                    past: list[tuple[str, float]]) -> str:
    """首年全年经营利润减去已公布部分，剩余季度要达到的利润率是否可能。不可能给理由，否则空串。

    `past`：本公司往年 [(期末, 剩余季度利润率 − 同期已公布利润率)]，季节性强的公司靠它放行。"""
    rest = fy_rev - ytd_rev
    if ytd_ebit is None or ytd_rev <= 0 or rest <= 0:
        return ""
    m_ytd, m_rest = ytd_ebit / ytd_rev, (fy_ebit - ytd_ebit) / rest
    d = m_rest - m_ytd
    if abs(d) <= REMAINDER_PP:
        return ""
    hist = [x for _, x in past[-5:]]
    if hist and min(hist) - REMAINDER_HIST_PP <= d <= max(hist) + REMAINDER_HIST_PP:
        return ""
    return (f"首年假设的全年经营利润 {fy_ebit:,.0f} 百万美元，减去已公布的 {ytd_ebit:,.0f} 百万，剩余季度经营利润率只能是 "
            f"{m_rest:.1%}，而已公布季度是 {m_ytd:.1%}" + ("，也超出本公司往年的差距" if hist else ""))
