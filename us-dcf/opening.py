"""期初口径（设计 docs/design/2026-12-26-dcf-assumptions-v2.md 第一、二节）：股数、税率、营运资金目标、
稳态资本开支、最近一期季报的权益桥。金额百万美元，股数百万股。"""

from __future__ import annotations

import datetime as dt

import current_investments
import debt_tags
import equity_method
import numpy as np
import pandas as pd
import private_equity
import us_data as D

UNVESTED_MIN = 0.02                # 期初、期末在外股数都比基本加权平均多出此比例，才算有未兑现的奖励股
SAME_SHARES = 0.10                 # 与封面股数相差超过一成，不是同一口径
YTD_TAX_GAP = 0.05                 # 今年累计税率离近三年中位数超过此数，多半有一次性税款
TREND_GAP = 0.10                   # 四年同向且最新值离均值超过此比例，目标取最新值
TAX_DEFAULT, TAX_RANGE = 0.21, (0.05, 0.35)


# ---------- 股数 ----------
def _latest_quarter(g: dict, tags: list[str]) -> tuple[str, str, float] | None:
    """最近一个单季的 (起, 止, 百万股)。"""
    best = None
    for t in tags:
        for x in g.get(t, {}).get("units", {}).get("shares", []):
            if x.get("start") and 70 <= (dt.date.fromisoformat(x["end"]) - dt.date.fromisoformat(x["start"])).days <= 110:
                k = (x["end"], x.get("filed", ""))
                if best is None or k > best[0]:
                    best = (k, (x["start"], x["end"], x["val"] / 1e6))
        if best:
            return best[1]
    return None


def _outstanding(g: dict, near: dt.date, cover: float) -> float | None:
    """`near` 当天（前后 5 天内）的在外股数，百万股。与封面股数差一成以上的不要：可口可乐的已发行股数含库存股。"""
    for t in ("CommonStockSharesOutstanding", "CommonStockSharesIssued"):
        xs = [x for x in g.get(t, {}).get("units", {}).get("shares", [])
              if not x.get("start") and abs((dt.date.fromisoformat(x["end"]) - near).days) <= 5]
        v = max(xs, key=lambda x: x.get("filed", ""))["val"] / 1e6 if xs else 0
        if v and abs(v / cover - 1) < SAME_SHARES:
            return v
    return None


def share_count(g: dict, cover: float) -> dict:
    """每股价值用的股数 = 封面股数 − 未兑现的限制性奖励股 + 期权等摊薄（库存股法，取公司披露）。

    特斯拉 2026 年三季报：在外 39.53 亿股里有约 7.1 亿股是马斯克尚未兑现的奖励，不参与每股收益；直接用封面股数，
    每股价值少算一成多。只看一季的期初和期末：季内增发只会让期末偏高，不会两头都高。"""
    out = dict(cover=float(cover), unvested=0.0, dilution=0.0, note="")
    b = _latest_quarter(g, ["WeightedAverageNumberOfSharesOutstandingBasic"])
    if b:
        s, e, basic = b
        o0 = _outstanding(g, dt.date.fromisoformat(s) - dt.timedelta(days=1), cover)
        o1 = _outstanding(g, dt.date.fromisoformat(e), cover)
        if o0 and o1 and basic > 0 and min(o0, o1) / basic - 1 > UNVESTED_MIN:
            out["unvested"] = o1 - basic
            out["note"] = (f"{e} 在外 {o1:,.0f} 百万股，当季基本加权平均只有 {basic:,.0f} 百万股，季初也有同样差距："
                           "差额按尚未兑现的限制性奖励股扣除")
        d = _latest_quarter(g, ["WeightedAverageNumberOfDilutedSharesOutstanding"])
        if d and d[:2] == (s, e) and d[2] > basic and abs((basic + out["unvested"]) / cover - 1) < SAME_SHARES:
            out["dilution"] = d[2] - basic
    out["shares"] = out["cover"] - out["unvested"] + out["dilution"]
    return out


# ---------- 税率 ----------
def tax_history(inc: pd.DataFrame, equity_income: dict) -> list[float | None]:
    """逐年有效税率，分母不含权益法投资收益（那部分已是税后）。亏损年份为 None。

    权益法收益在不在税前利润里各公司不同：税前利润 − 所得税 = 净利润，就是已含在里面。"""
    v = lambda c, e: float(inc.loc[e, c]) if c in inc.columns and pd.notna(inc.loc[e, c]) else None
    out = []
    for e in inc.index:
        pt, tx, ni = v("税前利润", e), v("所得税", e), v("净利润", e)
        if not pt:
            ebit = v("经营利润", e)
            pt = None if ebit is None else ebit - (v("利息支出", e) or 0)
        eq = float(equity_income.get(e) or 0.0)
        if pt and eq and ni is not None and tx is not None and abs(pt - tx - ni) < 0.5 * abs(eq):
            pt -= eq
        out.append(None if not pt or pt <= 0 or tx is None else tx / pt)
    return out


def tax_rate(hist: list, ytd: float | None = None) -> tuple[float, str]:
    """第 1–5 年的有效税率默认值与说明：近三年中位数；今年已公布季度的累计税率相差不大时用它。"""
    xs = [x for x in hist if x is not None and np.isfinite(x)][-3:]
    if not xs:
        return TAX_DEFAULT, f"没有可用的历史税率，暂用 {TAX_DEFAULT:.0%}，请核对"
    med = float(np.clip(np.median(xs), *TAX_RANGE))
    note = f"近三年 {'／'.join(f'{x:.1%}' for x in xs)}，中位数 {np.median(xs):.1%}"
    if ytd is None or not 0 < ytd < 0.60:
        return med, note
    if abs(ytd - med) <= YTD_TAX_GAP:
        return float(np.clip(ytd, *TAX_RANGE)), note + f"；取今年已公布季度的 {ytd:.1%}"
    return med, note + f"；今年已公布季度为 {ytd:.1%}，相差较大，可能有一次性税款，未采用"


def ytd_tax(g: dict, last: str) -> float | None:
    """今年已公布季度的累计税率（分母不含权益法收益）；只公布一季时波动大，不给。"""
    rev = D._quarter_facts(g, D.TAGS_IS["营业收入"])
    if sum(1 for _, e in rev if e > last) < 2:
        return None
    pt, tx, ni = (D._ytd_fact(g, D.TAGS_IS[k], last) for k in ("税前利润", "所得税", "净利润"))
    if not pt or pt <= 0 or tx is None:
        return None
    eq = D._ytd_fact(g, [equity_method.INCOME], last) or 0.0
    if eq and ni is not None and abs(pt - tx - ni) < 0.5 * abs(eq):
        pt -= eq
    return tx / pt if pt > 0 else None


# ---------- 营运资金与资本开支 ----------
def wc_target(hist: list) -> float:
    """周转天数或占比在第 5 年要到的水平：近三年均值；四年同向变化且最新值已明显偏离时取最新值。没有数据为 0。"""
    xs = [float(x) for x in hist if x is not None and np.isfinite(x)]
    if not xs:
        return 0.0
    mean, d = float(np.mean(xs[-3:])), np.diff(xs[-4:])
    if len(d) == 3 and (all(d > 0) or all(d < 0)) and abs(xs[-1] - mean) > TREND_GAP * abs(mean):
        return xs[-1]
    return mean


def steady_capex(ppe_to_rev: float, dep: float, g: float) -> float:
    """固定资产净额/营收 保持在 `ppe_to_rev` 时每年要的资本开支/营收。"""
    return ppe_to_rev * (dep + g) / (1 + g)


# ---------- 权益桥 ----------
_ITEMS = dict(cash="现金与短期投资", debt="有息负债", mi="少数股东权益", mezz="夹层权益", nonop="非经营资产")


def _only(out: dict) -> dict:
    """去掉只供回退用的年报分项。"""
    out.pop("sti", None); out.pop("uplift", None)
    return out


def bridge(g: dict, last: str, annual: dict) -> dict:
    """企业价值到股东价值用的余额，取年报之后最近一期季报；没有季报就是年报数。

    `annual`：年报口径的 {cash, debt, mi, mezz, nonop}，`cash` 含短期投资，`sti` 是其中的短期投资；
    `uplift`：非经营资产里联营公司市值高出账面的部分。季报里取不到、而年报有的项目沿用年报，并在 `note` 写明。"""
    ends = {x["end"] for x in g.get("Assets", {}).get("units", {}).get("USD", [])
            if x.get("form", "").startswith("10-Q") and x["end"] > last}
    out = dict(annual, end=last, years=0.0, note="年报之后没有季报，用年报余额")
    if not ends:
        return _only(out)
    end = max(ends)
    g2 = debt_tags.add_debt(current_investments.add_tied(g))
    cols = {}
    for name, tags in D.TAGS_BS.items():
        x = D._facts_by_end(g2, tags, False, forms=("10-Q", "10-K")).get(end)
        if x:
            cols[name] = [x[0] / D.MN]
    bal = pd.DataFrame(cols, index=[end], dtype=float)
    D._derive_bs(bal, {})
    v = lambda c: float(bal.loc[end, c]) if c in bal.columns and pd.notna(bal.loc[end, c]) else None
    got, kept = {}, []
    cash, sti = v("现金及等价物"), v("短期投资")
    if sti is None and annual.get("sti"):        # 季报没有短期投资的标签，年报有：沿用年报，不当 0
        sti = annual["sti"]; kept.append("短期投资")
    got["cash"] = None if cash is None else cash + (sti or 0.0)
    debts = [v(c) for c in ("短期借款", "一年内到期债务", "长期债务")]
    got["debt"] = None if all(x is None for x in debts) else sum(x or 0.0 for x in debts)
    got["mi"], got["mezz"] = v("少数股东权益"), v("夹层权益")
    em = equity_method.reclass(g2, bal, [end])
    private_equity.reclass(g2, bal, [end])
    lti = v("长期投资")
    up = float((em or {}).get("uplift") or 0.0)
    if annual.get("uplift") and not equity_method._at(g2, equity_method.QUOTED, end):
        up = annual["uplift"]                    # 上市联营公司的市值多半只在年报披露：高出账面的部分沿用年报
        kept.append("联营公司市值高出账面的部分")
    got["nonop"] = None if lti is None else lti + up
    for k, x in got.items():
        if x is None:
            if annual[k]:
                kept.append(_ITEMS[k])
        else:
            out[k] = x
    _only(out)
    half = annual["debt"] and out["debt"] < 0.5 * annual["debt"]
    out["end"] = end
    out["years"] = round((dt.date.fromisoformat(end) - dt.date.fromisoformat(last)).days / 365.0, 4)
    out["note"] = f"取自 {end} 季报" + (f"；{'、'.join(kept)}季报里没有取到，沿用年报 {last}" if kept else "")
    if half:
        out["note"] += f"；⚠ 有息负债 {out['debt']:,.0f}，不到年报 {annual['debt']:,.0f} 的一半，请核对是还清了还是没取到"
    return out


# ---------- 采购承诺（只展示）----------
_COMMIT = ("UnrecordedUnconditionalPurchaseObligationBalanceSheetAmount", "PurchaseObligation", "LongTermPurchaseCommitmentAmount")


def commitments(g: dict, last: str) -> dict:
    """已签、还没入账的采购承诺（百万美元），取最近一次披露；早于最近年报的不要。没披露给空。

    各公司用的标签不同、范围也不同：同一天有几个数时取最大的，并写明日期。"""
    xs = [(x["end"], x["val"] / 1e6) for t in _COMMIT for x in g.get(t, {}).get("units", {}).get("USD", [])
          if not x.get("start") and x["end"] >= last and x["val"] > 0]
    if not xs:
        return {}
    end = max(e for e, _ in xs)
    v = max(v for e, v in xs if e == end)
    return dict(amount=v, end=end, note=f"公司披露截至 {end} 的采购承诺 {v:,.0f} 百万美元")
