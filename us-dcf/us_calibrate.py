# -*- coding: utf-8 -*-
"""美股 DCF 模板 — 假设校准层。从历史财报推导可编辑的假设，单位百万美元。

与 A 股版的分工一致：本层只做「从历史推导数字」，不写 Excel、不做估值判断。

FINC6021 方法在本层的落点：
  · 债务成本 kd 不再拍脑袋 —— Altman Z-score → 合成评级 → ICE BofA 实时利差（Ch.4）
  · β 同时给 5 年与 2 年两个窗口 —— 课程明确把窗口长度列为判断项（Ch.4）
  · 可持续增长率 g = (1−派息率)×ROE 作为终值 g 的独立交叉校验（公式表）
  · 经营杠杆度 DOL —— 解释为什么表面相似的公司理应有不同倍数（Ch.8）
"""
from __future__ import annotations
import datetime as dt
import numpy as np, pandas as pd
import equity_method
import input_checks
import nol
import opening
import us_data as D
import us_rates as R_
import valuation_lib as VL


def _mean(xs, default=0.0, n=3):
    xs = [float(x) for x in xs if x is not None and np.isfinite(x)]
    return float(np.mean(xs[-n:])) if xs else default


def _safe(df, col, idx, default=0.0):
    if col not in df.columns:
        return default
    v = df.loc[idx, col]
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    return default if not np.isfinite(v) else v


def _beta(px: pd.DataFrame, mkt: pd.DataFrame, years: int) -> tuple[float, float, int]:
    a = px["Close"].pct_change().dropna()
    b = mkt["Close"].pct_change().dropna()
    j = pd.concat([a, b], axis=1, join="inner").tail(252 * years)
    j.columns = ["s", "m"]
    if len(j) < 60 or j["m"].var() == 0:
        return 1.0, 1.0, len(j)
    raw = float(np.cov(j["s"], j["m"])[0, 1] / np.var(j["m"]))
    # Blume 调整：β 长期向 1 均值回归
    return round(0.67 * raw + 0.33, 4), round(raw, 4), len(j)


def _fade(g0: float, g_term: float, n: int, fade_n: int | None = None) -> list[float]:
    """默认增速路径：从最近一年实际增速【线性衰减】至永续增速。

    ⚠ fade_n 与 n 必须解耦。曾经 fade_n 就等于 n（明确期年数），
    于是 `--years 5 → 10` 不只是多建模 5 年，而是把衰减期整整拉长一倍 ——
    实测 NVDA 因此从 −39% 翻到 +121%，一个开关让结论完全反转且无任何提示。
    衰减期是「竞争优势能维持多久」的判断（核心假设）；明确期只是建模粒度（技术选择）。

    A 股版用「历史均值 × 全期不变」，对中国工业股够用；套到美股高成长股上会失控 ——
    实测 NVDA 近 4 年增速均值约 102%，平推 5 年后营收会到 7.2 万亿美元，
    这个数字不是保守也不是激进，只是没有意义。

    线性衰减是【起点】不是预测：它仍然是黄底判断项，三档同值，请自行拉开。
    课程 Ch.6 的立场是收入预测要自上而下（市场规模×份额）或自下而上（产品线加总），
    任何机械外推都只是占位符。"""
    fade_n = n if fade_n is None else max(1, min(int(fade_n), n))
    if n <= 1:
        return [round(g_term, 4)]
    if fade_n <= 1:
        return [round(g_term, 4)] * n
    head = [round(g0 + (g_term - g0) * i / (fade_n - 1), 4) for i in range(fade_n)]
    return head + [round(g_term, 4)] * (n - fade_n)


# 首年按季度锚定的规则 —— 自 ashare_calibrate 原样移植（只换科目名与金额单位），
# 两个引擎同一条规则。
G_RANGE = (-0.75, 2.0)   # 年初至今同比的合理范围（用户决定，2026-10-19）


FADE = 0.9          # 首年未公布季度：最近一季同比逐季打的折（历史检验后定，2026-12-27）
ONE_OFF_PP = 0.05   # 去年同季一次性项目的识别阈值（毛利率相差 5 个百分点，2026-12-02）


def _gm(rev, cogs):
    return 1 - sum(cogs) / sum(rev)


def one_off_quarters(prev_rev, prev_cogs, cur_rev, cur_cogs) -> list[dict]:
    """去年参与年初至今同比的季度（第 1..k 季）里，哪些有一次性项目。两条同时成立才算：

    - 该季毛利率与去年其余三季合计毛利率相差超过 `ONE_OFF_PP`；
    - 该季毛利率与本年同季毛利率也相差超过 `ONE_OFF_PP` —— 强季节性公司本年同季会同样偏离，不算。

    NVDA 2026-11：去年 Q1（截至 2025-04-27）毛利率 60.5%，其余三季 73.8%，本年 Q1 74.9%。按营业成本
    同比外推，Q3、Q4 毛利率被推到 80%、81%，全年锚定 78.27%，已公布季度只有 74.9%～75.0%。"""
    out = []
    for j in range(len(cur_rev)):
        gm = 1 - prev_cogs[j] / prev_rev[j]
        rest = _gm([x for i, x in enumerate(prev_rev) if i != j], [x for i, x in enumerate(prev_cogs) if i != j])
        cur = 1 - cur_cogs[j] / cur_rev[j]
        if abs(gm - rest) > ONE_OFF_PP and abs(gm - cur) > ONE_OFF_PP:
            out.append(dict(q=j + 1, gm=gm, rest_gm=rest, cur_gm=cur))
    return out


def quarterly_estimate(prev_rev, prev_cogs, cur_rev, cur_cogs, day_factor: float = 1.0, *,
                       ytd: bool = False, fade: float | None = None) -> tuple[dict | None, str]:
    """首个预测年按季度估算。返回 (估算, 不锚定的原因)；能估算时原因为空串。

    **规则只在这里定义一份**：工作簿第三小节用活公式实现同一规则，us_verify
    独立重算，ir-agent 只读本函数写进中期块的结果。

    - 已公布的季度用实际；
    - 未公布的季度 = 去年同季 × (1 + **最近一季同比** × `FADE` 的 j 次方)，j 是离最近一季的季数，营收与营业
      成本**各用各的同比**（保留各自的季节性）。最近一季比年初至今合计更能反映现在（周期反转、新品放量、
      并购并表），打折是因为高增速通常回落、深跌通常收窄；
    - **去年同季有一次性项目**（`one_off_quarters`，2026-12-02）：未公布季度的营业成本改为「该季估算营收 ×
      （1 − 本年已公布季度合计毛利率）」—— 去年同季的减值、核销会让成本同比失真。`cogs_mode` 记
      "yoy" / "ytd_gm"；
    - 首年三档相同：它是实际 + 机械外推，不是判断，情景分化从第 2 年开始。

    2026-12-27 起用最近一季的同比。此前用年初至今同比（`ytd=True` 仍可算，旧工作簿的核对与并排对照用）。
    依据是历史检验（scripts/first_year_check.py，35 家美股 391 个年度、30 家 A 股 446 个年度）：已公布 1、2、3
    季时，全年营收的平均误差美股 7.5%、4.5%、2.5% 降到 6.8%、3.9%、2.2%，A 股 14.3%、9.7%、5.8% 降到
    12.7%、8.9%、5.5%。营业成本一律按已公布季度毛利率算的做法也试过，A 股毛利率没有变准，没有采用。

    取代此前的「已披露 ÷ 近几年同期占比（最小/均值/最大）」三档锚定（2026-10-18，
    用户决定）。旧规则对周期股失灵：牧原股份近 4 年上半年占比 0.355～0.530，用
    均值 0.44 反推全年营收约 1346 百万美元，按三季度销售简报推算只有约 1185 百万美元，
    高估 13.6%，且首年是后续年份复合的基数。

    **不锚定**（首年回到增速判断项）的情形，原因如实写出：
    - 本年没有已公布季度；去年任一季度、本年任一已公布季度缺数据；
    - 参与计算的任一季度不为正（终审 2026-10-19：报表追溯重述后「全年 − 前三季」
      可能为负，外推出负的季度营收）；
    - 营收或营业成本的年初至今同比、最近一季同比超出 `G_RANGE`（去年同季基数极小时同比可达
      +9900%，全年营收凭空膨胀几十倍）。

    `day_factor`：未公布季度再乘的天数系数（`day_factor()`；默认 1，即不调整）。

    `prev_*`：去年四个单季；`cur_*`：本年已公布的 k 个单季（1 ≤ k ≤ 3）。
    """
    k = len(cur_rev)
    if not 1 <= k <= 3 or len(cur_cogs) != k:
        return None, "本年没有已公布的季度"
    if len(prev_rev) != 4 or len(prev_cogs) != 4:
        return None, "去年季度数据不全"
    for who, rows in (("去年", (("营业收入", prev_rev), ("营业成本", prev_cogs))),
                      ("本年", (("营业收入", cur_rev), ("营业成本", cur_cogs)))):
        for item, seq in rows:
            for i, x in enumerate(seq):
                if x is None:
                    return None, f"{who} Q{i + 1} {item}缺失"
                if x <= 0:
                    return None, f"{who} Q{i + 1} {item}不为正（{x:.2f} 百万美元）"
    ytd_rev, ytd_cogs = sum(cur_rev) / sum(prev_rev[:k]) - 1, sum(cur_cogs) / sum(prev_cogs[:k]) - 1
    last_rev, last_cogs = cur_rev[-1] / prev_rev[k - 1] - 1, cur_cogs[-1] / prev_cogs[k - 1] - 1
    g_rev, g_cogs = (ytd_rev, ytd_cogs) if ytd else (last_rev, last_cogs)
    lo, hi = G_RANGE
    for item, g in (("营收年初至今", ytd_rev), ("营业成本年初至今", ytd_cogs)) if ytd else (
            ("营收年初至今", ytd_rev), ("营业成本年初至今", ytd_cogs), ("营收最近一季", last_rev), ("营业成本最近一季", last_cogs)):
        if not lo <= g <= hi:
            return None, (f"{item}同比 {g:+.1%} 超出 {lo:.0%}～+{hi:.0%} 的合理范围"
                          "（去年同季基数过小或数据异常）")
    fade = 1.0 if ytd else FADE if fade is None else fade
    est_rev = list(cur_rev) + [x * (1 + g_rev * fade ** j) * day_factor for j, x in enumerate(prev_rev[k:], 1)]
    one_off = one_off_quarters(prev_rev, prev_cogs, cur_rev, cur_cogs)
    gm_ytd = _gm(cur_rev, cur_cogs)
    if one_off:
        est_cogs = list(cur_cogs) + [r * (1 - gm_ytd) for r in est_rev[k:]]
    else:
        est_cogs = list(cur_cogs) + [x * (1 + g_cogs * fade ** j) * day_factor for j, x in enumerate(prev_cogs[k:], 1)]
    return dict(k=k, g_rev=g_rev, g_cogs=g_cogs, est_rev=est_rev, est_cogs=est_cogs,
                fy_rev=sum(est_rev), fy_cogs=sum(est_cogs),
                cogs_mode="ytd_gm" if one_off else "yoy", one_off=one_off, gm_ytd=gm_ytd, fade=fade), ""



ANCHOR_OFF_REASON = "上游关闭首年锚定：ir-agent 美股版首年直接用判断项（用户 2026-10-27 决定）"


def cogs_mode_note(it: dict) -> str:
    """工作簿「营业成本外推方式」行的 F 列说明（建表与 agent 说明共用一个口径）。"""
    one_off = it.get("one_off") or []
    if not one_off:
        return "按营业成本自己的最近一季同比（去年参与比较的季度里没有偏离 5 个百分点以上的一次性项目）"
    why = "；".join(f"去年第 {o['q']} 季毛利率 {o['gm']:.2%}，其余三季 {o['rest_gm']:.2%}，"
                   f"本年同季 {o['cur_gm']:.2%}，判为一次性项目" for o in one_off)
    return f"{why}：未公布季度营业成本 = 营收 ×（1 − 本年已公布季度毛利率 {it['gm_ytd']:.2%}）"


def anchor_interim(itm: dict | None, enabled: bool = True) -> tuple[dict | None, str | None]:
    """中期块 → (带首年估算的中期块, 不锚定的原因)。不锚定时 fy_rev / fy_cogs 为 None。

    `enabled=False`：上游（ir-agent 美股版）关闭锚定 —— 中期块照样保留（工作簿第三小节写明
    「本次不锚定」与原因），只是不估算首年，`off` 标出这是主动关闭而非数据不足。"""
    if not itm:
        return itm, None
    if not enabled:
        return {**itm, "fy_rev": None, "fy_cogs": None, "off": True}, ANCHOR_OFF_REASON
    if itm.get("skip"):
        return {**itm, "fy_rev": None, "fy_cogs": None}, itm["skip"]
    qe, why = quarterly_estimate(itm["q_prev_rev"], itm["q_prev_cogs"], itm["q_cur_rev"], itm["q_cur_cogs"])
    if not qe:
        return {**itm, "fy_rev": None, "fy_cogs": None}, why
    out = {**itm, **{k: qe[k] for k in _EST}}
    out["days"], out["ytd"] = _day_view(itm, qe), _ytd_view(itm)
    return out, None


_EST = ("k", "g_rev", "g_cogs", "est_rev", "est_cogs", "fy_rev", "fy_cogs", "cogs_mode", "one_off", "gm_ytd", "fade")
DAY_TOL = 4                                    # 天数差到这么多才提示


def day_factor(d: dict) -> float:
    """未公布季度的天数系数：把最近一季的「总额同比」换成「每天同比」，再乘上未公布季度自己的天数变化。"""
    return (d["prev"][-1] / d["cur"][-1]) * (d["cur_rem"] / d["prev_rem"])


def _day_view(itm: dict, qe: dict) -> dict | None:
    """天数差异与「按天数调整后的首年」。只并排给人看；采用与否由人定（`adopt_days`）。"""
    d = itm.get("days_raw")
    if not d:
        return None
    adj, why = quarterly_estimate(itm["q_prev_rev"], itm["q_prev_cogs"], itm["q_cur_rev"], itm["q_cur_cogs"], day_factor(d))
    if not adj:
        return None
    base = sum(itm["q_prev_rev"])
    diff, rem = sum(d["cur"]) - sum(d["prev"]), d["cur_rem"] - d["prev_rem"]
    return {**d, "diff": diff, "diff_rem": rem, "show": max(abs(diff), abs(rem)) >= DAY_TOL, "factor": day_factor(d),
            **{k: adj[k] for k in ("est_rev", "est_cogs", "fy_rev", "fy_cogs")},
            "growth": adj["fy_rev"] / base - 1, "gm": 1 - adj["fy_cogs"] / adj["fy_rev"],
            "growth_now": qe["fy_rev"] / base - 1, "gm_now": 1 - qe["fy_cogs"] / qe["fy_rev"], "used": False}


def _ytd_view(itm: dict) -> dict | None:
    """其余季度改按年初至今同比外推（2026-12-27 之前的规则）时的首年增速。只作对照，没有开关。"""
    q, _ = quarterly_estimate(itm["q_prev_rev"], itm["q_prev_cogs"], itm["q_cur_rev"], itm["q_cur_cogs"], ytd=True)
    return q and {"yoy": q["g_rev"], "growth": q["fy_rev"] / sum(itm["q_prev_rev"]) - 1}


def adopt_days(itm: dict | None) -> dict | None:
    """人选了「采用」：首年换成按天数调整后的估算。没有天数差异可用时原样返回。"""
    d = (itm or {}).get("days")
    if not d or not d.get("show") or not itm.get("fy_rev"):
        return itm
    return {**itm, **{k: d[k] for k in ("est_rev", "est_cogs", "fy_rev", "fy_cogs")}, "days": {**d, "used": True}}


def other_cost_hist(resid: list) -> list:
    """其他经营损益 / 营收（收益为正）→ 其他经营费用率（费用为正），与研发、销售管理费用率同向。"""
    return [None if x is None or not np.isfinite(x) else round(-float(x), 4) for x in resid]


def nonop_note(st: dict) -> str:
    """非经营资产里权益法持股与非上市股权的计价说明，写进工作簿。"""
    em, pe = (((st.get(k) or {}).get("note") or "") for k in ("equity_method", "private_equity"))
    return "；".join(s for s in ((f"权益法持股：{em}" if em else ""), pe) if s)


def nonop_assets(o: dict, st: dict) -> float:
    """非经营资产 = 长期投资（含权益法持股与非上市股权账面）+ 权益法持股市值高出账面的部分（`equity_method`）。"""
    return round(o["lti"] + float((st.get("equity_method") or {}).get("uplift") or 0.0), 1)


# 少于五个观测的相关系数没有信息量，用 0（2026-12-23）。目前只取五年历史、最多四个观测，所以实际上总是 0
RHO_MIN_OBS = 5


def growth_margin_rho(g_hist: list, gm_hist: list) -> tuple[float, int]:
    """历史营收增速与同年毛利率的相关系数、观测数。`gm_hist` 比 `g_hist` 多最早一年。"""
    gm = gm_hist[1:]
    n = min(len(g_hist), len(gm))
    if n < RHO_MIN_OBS or np.std(g_hist) == 0 or np.std(gm) == 0:
        return 0.0, n
    return float(np.corrcoef(g_hist, gm)[0, 1]), n


def input_problems(g: dict, st: dict) -> list[str]:
    """拒绝出每股价值的理由（`input_checks.check`）；利息只认毛额标签。"""
    bal, interest = st["balance"], D.series(g, D.INTEREST_GROSS)
    v = lambda c, e: _safe(bal, c, e, None)
    debts = ("长期债务", "一年内到期债务", "短期借款")
    return input_checks.check({e: dict(
        reported=any(v(c, e) is not None for c in debts),
        ltd=v("长期债务", e), oncl=v("其他非流动负债", e), assets=v("资产总计", e), interest=interest.get(e),
        debt=sum(_safe(bal, c, e) for c in debts)) for e in st["ends"]})


# 历史取几年（与预测年数解耦）。预测期改 10 年后曾用同一个 nyears 取历史 —— PLTR 2020 年才上市，要 2018 年
# 报表，关键科目缺失拒绝出模型（2026-11-17）。
HIST_YEARS = 5


def _rate_inputs(rf: dict, sp: dict, erp: dict, geo: dict) -> list[dict]:
    """折现率各输入的来源记录（`us_rates.item`）；用没用常量由上层据此告警。"""
    # 地区加权成功时工作簿里的 ERP 是加权后的数，这里是加权前的 —— 名称写明，免得对不上
    out = [rf, sp, R_.item("股权风险溢价" + ("（地区加权前的基准）" if geo["ok"] else ""), erp["erp"], erp["date"] if erp["status"] == "live" else "", erp["source"],
                           erp["status"], "" if erp["status"] == "live" else "Damodaran 月度表没取到")]
    if geo["ok"]:
        out.append(dict(R_.item("地区加权后的风险溢价", geo["erp"], "", geo["source"], geo["status"],
                                "；".join([geo["why"]] * (geo["status"] == "backup")
                                          + [n for n in geo["notes"] if n != geo["warn"]])), warn=geo["warn"]))
    else:
        out.append(R_.item("地区风险溢价", erp["erp"], "", "纯美国 ERP", "degraded", geo["note"].split(" —— ")[0]))
    return out


def _cash_hist(years, capex, dep, tax, tax_note, other, ppe_rev, deprate, g) -> dict:
    """第③步判断资本开支率与有效税率的参照（`opex_judg.cash_lines`）。"""
    rnd = lambda xs: [None if x is None or not np.isfinite(x) else round(float(x), 4) for x in xs]
    return {"years": years, "资本开支率": rnd(capex), "有效税率": rnd(tax), "dep_rev": rnd(dep), "tax_note": tax_note,
            "ytd_capex": round(other["capex"] / other["rev"], 4) if other.get("n") and other.get("capex") is not None else None,
            "ppe_rev": round(ppe_rev, 4), "deprate": round(deprate, 4), "g": round(g, 4),
            "steady_capex": round(opening.steady_capex(ppe_rev, deprate, g), 4)}


def calibrate(symbol: str, nyears: int = 5, fade_years: int | None = None, *,
              stmts: dict | None = None, quote: dict | None = None,
              px: pd.DataFrame | None = None, mkt: pd.DataFrame | None = None,
              facts: dict | None = None, shares: float | None = None,
              splits: list | None = None, meta: dict | None = None,
              anchor: bool = True, press_release_html: str | None = None,
              as_of: dt.date | None = None, rf: dict | None = None, spread_lookup=None,
              geo: dict | None = None) -> dict:
    """校准。上游（ir-agent）可注入数据，注入的部分不再自行取数：

    - stmts：与 `D.statements` 同形状的报表（事实账本供数，分析层与估值层同源）；
    - quote：`dict(source, price)`（账本里的现价，FMP → Tiingo）；
    - px / mkt：个股与标普 500 的日线收盘（列名 Close，索引为日期），β 回归用；
    - facts：us-gaap 事实（ir-agent 已落快照、按分析时点过滤过的同一份 companyfacts）；
    - shares：封面在外股数（百万股）；splits：拆股记录 [(除权日, 比例)]；
    - press_release_html：业绩 8-K（EX-99.1）原文，只在该季 10-Q 尚未申报时传入；去年同季列与
      XBRL 对上才把那一季实际值并入首年锚定（`us_data.quarter_from_press_release`）；
    - as_of：分析时点。无风险利率、利差、ERP 只取当时看得到的，折现起点也按它算；不给即今天；
    - rf：账本里的十年期美债 {value, date, source}；spread_lookup：按 FRED 序列号查利差（见 `us_rates`）；
    - geo：SEC 年报的地区收入表 {tables, totals, fy, filed}（见 `us_data.geo_weighted_erp`）。

    独立使用时仍走 yfinance → Stooq（Stooq 现为 JS 验证页，yfinance 需另装）。
    """
    meta = meta if meta is not None else D.resolve(symbol)   # 注入时不再直连 SEC
    D.assert_non_financial(meta)
    g = D.prepare(facts if facts is not None else D.facts(meta["cik"]))
    st = stmts if stmts is not None else D.statements(g, meta["ticker"], HIST_YEARS, splits=splits)
    inc, bal, cfs, shr = st["income"], st["balance"], st["cashflow"], st["shares"]
    ends = st["ends"]
    last = ends[-1]

    q = quote if quote is not None else D.quote(meta["ticker"])
    sh_dei = shares if shares is not None else D.shares_outstanding(meta["cik"])
    cover = sh_dei if np.isfinite(sh_dei) else q.get("shares", np.nan)
    if not np.isfinite(cover):
        raise D.DataError("取不到在外股数（dei 与行情源均无），无法折算每股价值。")
    sh = opening.share_count(g, cover)
    shares = sh["shares"]
    mktcap = q["price"] * shares

    rf_in = R_.riskfree(as_of, rf)
    rf = rf_in["value"]
    erp_i = D.damodaran_erp(as_of=as_of)          # 市场隐含 ERP，每月更新
    itm, itm_skip = anchor_interim(D.interim_block(g, ends, press_release_html), enabled=anchor)   # 年报之后已披露的季度（首年锚定）
    geo = D.geo_weighted_erp(symbol, erp_i["erp"], sec=geo, as_of=as_of,       # 收入地域加权 ERP
                             revenue={e: _safe(inc, "营业收入", e) for e in ends})
    px = px if px is not None else D.prices(meta["ticker"])
    mkt = mkt if mkt is not None else D.index_prices()
    beta5, raw5, n5 = _beta(px, mkt, 5)
    beta2, raw2, n2 = _beta(px, mkt, 2)

    rev = inc["营业收入"]
    R = lambda col, sheet=inc: [
        (_safe(sheet, col, e) / rev[e]) if rev[e] else np.nan for e in ends]

    # ---------- 利润表结构 ----------
    gm_hist = [1 - _safe(inc, "营业成本", e) / rev[e] for e in ends]
    rd = _mean(R("研发费用"))
    # SG&A 的标签在各家之间不统一：合并标签优先，缺失时用「销售+管理」两项相加
    sga_hist = []
    for e in ends:
        v = _safe(inc, "销售及管理费用", e, np.nan)
        if not np.isfinite(v) or v == 0:
            v = _safe(inc, "销售费用", e) + _safe(inc, "管理费用", e)
        sga_hist.append(v / rev[e] if rev[e] else np.nan)
    sga = _mean(sga_hist)
    # 其余经营性损益全部收进残差项，保证历史经营利润【精确】对上报表。
    # 这样做的好处是：任何没被上面几项捕捉到的科目（重组、减值、诉讼和解……）
    # 都不会凭空消失，也不会被误当成利润。
    resid_hist = []
    for e, gmv, sg in zip(ends, gm_hist, sga_hist):
        gp = rev[e] * gmv
        rdv = _safe(inc, "研发费用", e)
        sgv = (sg if np.isfinite(sg) else 0) * rev[e]
        resid_hist.append((_safe(inc, "经营利润", e) - (gp - rdv - sgv)) / rev[e] if rev[e] else np.nan)
    resid = _mean(resid_hist)

    tax_hist = opening.tax_history(inc, D.series(g, [equity_method.INCOME]))
    taxr, tax_note = opening.tax_rate(tax_hist, opening.ytd_tax(g, last))
    other = D.other_op_detail(g, ends)

    ni_all = [_safe(inc, "净利润", e) for e in ends]
    nci = [_safe(inc, "少数股东损益", e) for e in ends]
    mi_share = (nci[-1] / ni_all[-1]) if ni_all[-1] else 0.0

    # ---------- 营运资本（天数口径）----------
    def days(col, base_col, sheet=bal, mult=365):
        out = []
        for e in ends:
            b = _safe(inc, base_col, e)
            v = _safe(sheet, col, e, np.nan)
            if b and np.isfinite(v):
                out.append(v / b * mult)
        return out
    # 第 5 年起的目标；第 1–5 年从基期实际值线性走过来。没有这个科目就是 0（此前填 45／40／60 天）
    have = lambda col, base: opening.wc_target(days(col, base))
    dso, dio, dpo = have("应收账款", "营业收入"), have("存货", "营业成本"), have("应付账款", "营业成本")
    ocap, oclp = opening.wc_target(R("其他流动资产", bal)), opening.wc_target(R("其他流动负债", bal))
    ppe_rev = _mean(R("固定资产净额", bal), .0)

    # ---------- 折旧 / 摊销 / 资本开支 / SBC ----------
    # 折旧率的分母用【期初】固定资产净额；分子用纯 PP&E 折旧（us_data 已把
    # 折旧与无形摊销拆开）。A 股版分子含无形摊销而分母只有固定资产，口径不严；此处不重蹈。
    dep_rate = []
    for i in range(1, len(ends)):
        p0 = _safe(bal, "固定资产净额", ends[i - 1])
        dp = _safe(cfs, "折旧", ends[i], np.nan)
        if p0 and np.isfinite(dp):
            dep_rate.append(dp / p0)
    deprate = _mean(dep_rate, .15)
    amort = _mean(R("摊销", cfs), .01)
    capex = _mean(R("资本开支", cfs), .05)
    sbc = _mean(R("股份支付", cfs), .02)
    buyback = _mean(R("回购", cfs), .0)
    div_paid = _mean([(_safe(cfs, "分红", e) / ni_all[i]) if ni_all[i] else np.nan
                      for i, e in enumerate(ends)], .20)
    payout = float(np.clip(div_paid, 0, 1))

    # ---------- 增长与毛利的历史统计 ----------
    g_hist = [float(rev[ends[i]] / rev[ends[i - 1]] - 1) for i in range(1, len(ends))]
    gm_mean = float(np.mean(gm_hist[-3:]))
    _rho, _rho_n = growth_margin_rho(g_hist, gm_hist)

    # ---------- 期初余额 ----------
    o = {}
    for k, col in [("cash", "现金及等价物"), ("sti", "短期投资"), ("ar", "应收账款"),
                   ("inv", "存货"), ("oca", "其他流动资产"), ("ppe", "固定资产净额"),
                   ("lti", "长期投资"), ("gw", "商誉"), ("intan", "无形资产"),
                   ("onca", "其他非流动资产"), ("ap", "应付账款"), ("ocl", "其他流动负债"),
                   ("cur", "一年内到期债务"), ("std", "短期借款"), ("ltd", "长期债务"),
                   ("oncl", "其他非流动负债"), ("mi", "少数股东权益"), ("eq", "归母权益"),
                   ("re", "留存收益"), ("ta", "资产总计"), ("tl", "负债合计"),
                   ("ca", "流动资产合计"), ("cl", "流动负债合计"),
                   ("rou", "经营租赁使用权资产"), ("lease_nc", "经营租赁负债_非流动")]:
        o[k] = _safe(bal, col, last)
    o["mezz"] = _safe(bal, "夹层权益", last)
    o["_check"] = o["ta"] - o["tl"] - o["eq"] - o["mi"] - o["mezz"]

    # ---------- 研发资本化（Damodaran）----------
    # 取【全部可得年度】而非只取建模用的 5 年：摊销期 5 年需要 6 期支出，
    # 10 年（制药）需要 11 期。年数不足会系统性低估研发资本，complete 标志会提示。
    _rd_all = D.series(g, D.TAGS_IS["研发费用"])
    _life = VL.rd_life(meta["sic"])
    rdcap = VL.capitalize_rd([_rd_all[k] for k in sorted(_rd_all) if k <= last], _life)
    o["rd_asset"] = rdcap["asset"]

    # ---------- 投入资本：两种口径 ----------
    o["nwc"] = o["ar"] + o["inv"] + o["oca"] - o["ap"] - o["ocl"]
    o["gwi"] = o["gw"] + o["intan"]
    ic = VL.invested_capital(dict(nwc=o["nwc"], ppe=o["ppe"], gwi=o["gwi"],
                                  onca=o["onca"], oncl=o["oncl"],
                                  debt=o["std"] + o["cur"] + o["ltd"],
                                  equity=o["eq"] + o["mi"], mezz=o["mezz"],
                                  cash=o["cash"], sti=o["sti"], lti=o["lti"]))
    o["ic_reported"] = ic["operating"]
    o["ic_rdcap"] = ic["operating"] + rdcap["asset"]

    debt = o["std"] + o["cur"] + o["ltd"]
    wd = float(min(max(debt / (debt + mktcap), 0.0), 0.60)) if (debt + mktcap) > 0 else 0.0

    # ---------- FINC6021：Z-score → 合成评级 → 实时利差 → kd ----------
    z = VL.altman_z(working_capital=o["ca"] - o["cl"], retained_earnings=o["re"],
                    ebit=_safe(inc, "经营利润", last), mkt_equity=mktcap,
                    total_liabilities=o["tl"], sales=float(rev[last]), total_assets=o["ta"])
    zdec = VL.z_decomposition(o["ca"] - o["cl"], o["re"], _safe(inc, "经营利润", last),
                              mktcap, o["tl"], float(rev[last]), o["ta"])
    kdinfo = VL.cost_of_debt(rf, z, spread_fn=lambda rating: R_.spread(rating, as_of, spread_lookup))
    # 利息没取到时不当 0（隐含利率会变成 0%），给 nan 让债务成本退到合成评级
    kd_implied = VL.implied_cost_of_debt(_safe(inc, "利息支出", last, np.nan), o["std"] + o["cur"], o["ltd"])

    irate = kd_implied if np.isfinite(kd_implied) else kdinfo["kd"]

    # ---------- FINC6021：可持续增长率交叉校验 ----------
    eqs = [_safe(bal, "归母权益", e) for e in ends]
    roe = (ni_all[-1] - nci[-1]) / np.mean(eqs[-2:]) if np.mean(eqs[-2:]) else np.nan
    g_sust = VL.sustainable_growth(payout, roe) if np.isfinite(roe) else np.nan
    g_ok, g_why = VL.sustainable_growth_is_meaningful(roe, o["eq"], o["ta"])

    # ---------- FINC6021：经营杠杆度 ----------
    fc_last = _safe(inc, "研发费用", last) + (sga_hist[-1] if np.isfinite(sga_hist[-1]) else 0) * rev[last]
    dol = VL.dol(fc_last, _safe(inc, "经营利润", last), taxr, _safe(cfs, "折旧摊销合计", last))

    # ---------- 权益桥：最近一期季报 ----------
    uplift = float((st.get("equity_method") or {}).get("uplift") or 0.0)
    bridge = opening.bridge(g, last, dict(cash=o["cash"] + o["sti"], sti=o["sti"], debt=debt, mi=o["mi"], mezz=o["mezz"],
                                          nonop=nonop_assets(o, st), uplift=uplift))
    # ---------- 估值基准日滚动（非 12-31 财年在这里体现）----------
    today = as_of or dt.date.today()
    fy_end = dt.date(int(last[:4]), int(last[5:7]), int(last[8:10]))
    roll = round((today - fy_end).days / 365.0, 3)

    fy_lab = lambda e: f"FY{e[:4]}A"
    g_term = min(.025, rf)            # 永续增长率不超过无风险利率（Damodaran）；与 A 股同一条规则
    proj_year = int(last[:4])
    return dict(
        meta=dict(ticker=meta["ticker"], name=meta["name"], cik=meta["cik"],
                  sic=meta["sic"], sic_desc=meta["sic_desc"], fye=meta["fye"], share_count=sh,
                  price=q["price"], shares=round(shares, 4), mktcap=round(mktcap, 1),
                  quote_source=q["source"], asof=today.isoformat(), rf=rf, rf_date=rf_in["date"],
                  rate_inputs=_rate_inputs(rf_in, kdinfo["spread_input"], erp_i, geo),
                  beta=beta5, beta_raw=raw5, beta_n=n5,
                  beta2=beta2, beta2_raw=raw2, beta2_n=n2,
                  nyears=nyears, last_annual=last, diag=st["diag"]),
        periods=dict(annual=ends, labels=[fy_lab(e) for e in ends],
                     proj=[f"FY{proj_year + i + 1}E" for i in range(nyears)]),
        stmts=dict(income=inc, balance=bal, cashflow=cfs, shares=shr),
        open=o, commit=opening.commitments(g, last),
        gen=dict(rd=round(rd, 5), sga=round(sga, 5), other_op=round(resid, 5),
                 tax=round(taxr, 4), tax_note=tax_note, nol=nol.opening_us(g, last, _safe(inc, "经营利润", last) or 0.0, .25), ppe_rev=round(ppe_rev, 5), mi_share=round(mi_share, 5),
                 dso=round(dso, 1), dio=round(dio, 1), dpo=round(dpo, 1),
                 ocap=round(ocap, 5), oclp=round(oclp, 5),
                 deprate=round(deprate, 4), amort=round(amort, 5),
                 sbc=round(sbc, 5), payout=round(payout, 4),
                 irate=round(irate, 5),
                 cash_yield=round(min(rf, 0.045), 4),
                 mincash=round(max(o["cash"] * 0.5, float(rev[last]) * 0.03), 1),
                 sweep=round(float(rev[last]) * 0.05, 1)),
        judg=dict(rf=rf, growth=_fade(g_hist[-1] if g_hist else .05, g_term, nyears,
                               fade_years if fade_years else min(nyears, 5)),
                  fade_years=int(fade_years) if fade_years else min(nyears, 5),
                  gm=[round(gm_mean, 4)] * nyears,
                  capex=[round(capex, 4)] * nyears,
                  sbc_path=[round(sbc, 5)] * nyears,
                  g_hist=[round(x, 4) for x in g_hist],
                  gm_hist=[round(x, 4) for x in gm_hist],
                  g_stats=(round(float(np.mean(g_hist)), 4), round(float(np.std(g_hist)), 4),
                           round(min(g_hist), 4), round(max(g_hist), 4)),
                  gm_stats=(round(gm_mean, 4), round(float(np.std(gm_hist)), 4),
                            round(min(gm_hist), 4), round(max(gm_hist), 4)),
                  buyback=round(buyback, 5),
                  # 费用率逐年历史：第③步判断项的参照（opex_judg.history_lines）。看趋势，不取均值
                  opex_hist={"years": [fy_lab(e) for e in ends],
                             "研发费用率": [round(float(x), 4) if np.isfinite(x) else None
                                        for x in R("研发费用")],
                             "销售及管理费用率": [round(float(x), 4) if np.isfinite(x) else None
                                             for x in sga_hist],
                             "其他经营费用率": other_cost_hist(resid_hist)},
                  other_op_detail=other,
                  cash_hist=_cash_hist([fy_lab(e) for e in ends], R("资本开支", cfs), R("折旧", cfs), tax_hist, tax_note,
                                       other, ppe_rev, deprate, g_term)),
        dcf=dict(rf=rf, erp=(geo["erp"] if geo["ok"] else erp_i["erp"]), beta=beta5, kd=kdinfo["kd"], wd=round(wd, 4),
                 # 终值税率用【合并边际税率】而非联邦法定税率：
                 # 21%（联邦）+ 5%（州加权）×(1 − 21%) = 24.95% ≈ 25%。
                 # 州税可在联邦税前扣除，所以不是简单相加。用 21% 会让终值 NOPAT
                 # 高估 5.06%，而终值占 EV 约 67–75%。
                 g=g_term, t_term=.25, midyear=1, roll=roll,
                 # 净负债等余额直接取最近一期季报（2026-12-26；此前从年末推算）
                 bridge=bridge, nonop=round(bridge["nonop"], 1), nonop_note=nonop_note(st), mi_mode=2,
                 rd_cap=1, rd_life=_life,
                 # 终值 ROIC 默认收敛至 WACC + 溢价（spec 2026-11-16，麦肯锡 RONIC）。终值 Beta 限在 0.8～1.2（Damodaran
                 # 稳定增长期的范围）；此前一律取 1，低 Beta 的公司因此被压低、高 Beta 的被抬高
                 roic_mode=2, beta_term=round(min(1.2, max(0.8, beta5)), 4)),
        rdcap=dict(**rdcap, rd_hist=[round(_rd_all[k], 1) for k in sorted(_rd_all)][-8:],
                   # 每个年报期按「截至该年的研发历史」资本化（比率页历史列用，终审 I1/C1）
                   by_period={k: {kk: VL.capitalize_rd([_rd_all[j] for j in sorted(_rd_all) if j <= k], _life)[kk]
                                  for kk in ("asset", "amort")} for k in sorted(_rd_all) if k <= last},
                   ic_reported=round(ic["operating"], 1), ic_financing=round(ic["financing"], 1),
                   ic_gap=ic["gap"], ic_rdcap=round(o["ic_rdcap"], 1)),
        erp_info=erp_i, interim=itm, interim_skip=itm_skip, geo=geo,
        course=dict(z=kdinfo["z"], zone=kdinfo["zone"], rating=kdinfo["rating"],
                    z_terms=zdec.get("terms"), z_d_share=zdec.get("d_share"),
                    kd_wacc_bp=round(VL.wacc_sensitivity_to_kd(wd, taxr) * 10000, 2),
                    rating_note="合成评级仅作默认值。投资级顶端 Z 无分辨力（D 项占 "
                                f"{zdec.get('d_share', 0):.0%}），且实测系统性高估 1–2 个子级"
                                "（实际 S&P：MSFT AAA、AAPL AA+、GOOGL AA+、NVDA AA）。"
                                "已知实际评级时请直接改「信用评级」这一格。",
                    spread=kdinfo["spread"], spread_src=R_.label(kdinfo["spread_input"]),
                    kd_implied=round(kd_implied, 5) if np.isfinite(kd_implied) else None,
                    roe=round(roe, 4) if np.isfinite(roe) else None,
                    g_sustainable=round(g_sust, 4) if np.isfinite(g_sust) else None,
                    g_sust_usable=g_ok, g_sust_note=g_why,
                    dol=round(dol, 3) if np.isfinite(dol) else None,
                    payout=round(payout, 4)),
        fin=dict(new_shares=0.0, issue_price=round(q["price"], 2), fee=.010,
                 year=1, use_capex=0.0, use_debt=0.0,
                 build_years=min(3, nyears), disc_years=0.0,
                 buyback_pct=round(buyback, 5)),
        _rho=round(_rho, 3), _rho_n=_rho_n,
        input_problems=input_problems(g, st) + input_checks.used_rate(irate),
        rev={e: float(rev[e]) for e in ends},
        # 各年营业成本：ir-agent 的 assume._base_margin_of 按年度从 rev / cogs 算基期毛利率
        cogs={e: float(_safe(inc, "营业成本", e)) for e in ends},
    )
