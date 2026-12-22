"""美股估值层的供数：让 us-dcf 与分析层用**同一份**数据。

A 股（`dcf_data.to_frames`）把账本铺成 ashare-dcf 的报表。美股不这么做：us-dcf 的报表要约
四十个科目，外加资产负债表倒挤、折旧摊销拆分、夹层权益、拆股还原等推导，账本只带其中一部分，
在这边重写一遍等于复制 us-dcf 已测试的抽取逻辑，两套迟早分叉。

做法：pipeline 已落快照的**同一份 companyfacts**，按分析时点过滤掉之后才申报的条目，交给 us-dcf
自己抽取；再把报表与账本的核心科目逐年对账，差异进告警（两层选标签的规则不同，可能有出入）。
行情也由 ir-agent 供给：现价取账本（FMP → Tiingo），日线取 Tiingo，标普 500 取 FRED。
"""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pandas as pd

from ir_agent.ledger import FactLedger, LookAheadError
from ir_agent.sources.us_periods import fiscal_label

US_DCF_DIR = Path(os.environ.get("US_DCF_DIR") or Path(__file__).resolve().parent.parent / "us-dcf")
MN = Decimal(10) ** 6
RECONCILE_TOL = Decimal("0.005")       # 0.5%：舍入与标签口径的正常差异之内
# us-dcf 报表科目 ↔ 账本键（对账用的核心科目）
CORE = (("income", "营业收入", "revenue"), ("income", "经营利润", "operating_profit"),
        ("income", "归母净利润", "net_profit_attr_parent"),
        ("balance", "资产总计", "total_assets"), ("balance", "归母权益", "equity_attr_parent"))


def pit_us_gaap(doc: dict, as_of: date) -> dict:
    """companyfacts 的 us-gaap 部分，只留 as_of 之前申报的条目（时点守卫）。"""
    cut = as_of.isoformat()
    out = {}
    for tag, node in (doc.get("facts", {}).get("us-gaap") or {}).items():
        units = {u: [x for x in arr if (x.get("filed") or "9999") <= cut]
                 for u, arr in (node.get("units") or {}).items()}
        units = {u: arr for u, arr in units.items() if arr}
        if units:
            out[tag] = {**{k: v for k, v in node.items() if k != "units"}, "units": units}
    return out


def splits_from_tiingo(rows: list[dict]) -> list[tuple[str, float]]:
    """Tiingo 日线的 splitFactor ≠ 1 的日子即拆股（合股为小于 1 的比例）。"""
    return [(r["date"][:10], float(r["splitFactor"])) for r in rows
            if r.get("splitFactor") not in (None, 1, 1.0)]


def close_frame(rows: list[dict], field: str) -> pd.DataFrame:
    """日线 → us-dcf 要的形状：列 Close、日期索引、升序。"""
    df = pd.DataFrame({"Close": [float(r[field]) for r in rows if r.get(field) is not None]},
                      index=pd.to_datetime([r["date"][:10] for r in rows if r.get(field) is not None]))
    return df.sort_index()


def reconcile(frames: dict, ledger: FactLedger, as_of: date, fye: str) -> list[str]:
    """报表（百万美元）与账本（美元）的核心科目逐年对账。账本没有的不比（缺了就是缺了）。"""
    out = []
    for table, col, key in CORE:
        df = frames.get(table)
        if df is None or col not in df.columns:
            continue
        for end in frames.get("ends") or list(df.index):
            v = df.loc[end, col] if end in df.index else None
            if v is None or pd.isna(v):
                continue
            period = fiscal_label(None, date.fromisoformat(str(end)[:10]), fye)
            try:
                led = ledger.get(key, period, as_of=as_of).value / MN
            except (KeyError, LookAheadError):
                continue
            ours = Decimal(str(float(v)))
            if led == 0:
                continue
            rel = abs(ours - led) / abs(led)
            if rel > RECONCILE_TOL:
                out.append(f"估值层与分析层 {col}@{period} 不一致：报表 {ours:.1f} vs 账本 {led:.1f} 百万美元"
                           f"（相对差 {rel:.2%}）—— 两层选取的 XBRL 标签可能不同")
    return out


def geo_members(sub: dict, fye: str, store, as_of: date) -> dict:
    """分析时点前最近一份 10-K 的地区收入表 `{tables, totals, fy, filed}`，供地区加权 ERP。读的是分部收入那一步
    已落的同一份快照，不多发请求；没有时给 `{why}`，分清「公司没披露」与「取数出错」（引擎退到备用来源并写明）。"""
    from ir_agent.sources import edgar, xbrl_instance

    k = next((f for f in xbrl_instance.recent_filings(sub, as_of) if f.form == "10-K"), None)
    if k is None:
        return {"why": "分析时点前没有 10-K"}
    base = f"https://www.sec.gov/Archives/edgar/data/{int(sub.get('cik') or 0)}/{k.accession.replace('-', '')}/"
    try:
        idx, _ = edgar.fetch_json_cached(base + "index.json", "sec_filing_index", store, as_of)
        name = xbrl_instance.instance_name(idx.get("directory", {}).get("item", []))
        t = xbrl_instance.geo_table(edgar.fetch_text_cached(base + name, "sec_xbrl_instance", store, as_of)[0], fye)
    except Exception as e:                                  # noqa: BLE001 —— 只是多一个来源，取不到就用备用
        return {"why": f"SEC 年报取数出错（{type(e).__name__}）"}
    return dict(t, filed=k.filed.isoformat()) if t else {"why": "SEC 年报没有披露地区收入拆分"}


def spread_lookup(as_of: date, store):
    """按 FRED 序列号查信用利差 → `us_rates.spread` 的 `lookup`：**早于**分析时点的最近一条 (小数, 日期)，落快照
    （当天的观测次日才公布）。取不到给 None 或抛 LookupError 说明原因，由引擎走备用来源。"""
    from ir_agent.sources import fred
    from ir_agent.sources.macro import MacroUnavailable

    def look(series_id: str):
        try:
            rows = [x for x in fred.history(series_id, as_of - timedelta(days=14), as_of, store) if x[0] < as_of]
        except MacroUnavailable as e:
            raise LookupError(str(e)) from None
        return (float(rows[-1][1]) / 100, rows[-1][0].isoformat()) if rows else None
    return look


def market_inputs(ticker: str, as_of: date, store, ledger: FactLedger) -> dict:
    """us-dcf 要的行情：现价（账本）、个股日线与拆股（Tiingo）、标普 500（FRED SP500）。"""
    from ir_agent.sources import fred
    from ir_agent.sources.edgar import normalize_ticker
    from ir_agent.sources.us_quotes import TIINGO_URL, QuoteUnavailable, _env, _http

    start = (as_of - timedelta(days=366 * 6)).isoformat()
    t = normalize_ticker(ticker).lower()
    # 网络异常、非 200 一律报行情不可用（审查 3.13：此前 RequestException 原样抛出）；异常文本可能带 key，不透传
    rows = _http(TIINGO_URL.format(ticker=t), "Tiingo 日线",
                 params={"startDate": start, "endDate": as_of.isoformat()},
                 headers={"Authorization": f"Token {_env('TIINGO_API_KEY')}"},
                 timeout=30)                # 6 年日线，慢代理下比报价慢：沿用原来的 30 秒
    if not isinstance(rows, list) or not rows:
        raise QuoteUnavailable(f"Tiingo 日线为空（{t}）")
    store.save(source="tiingo_daily_history", payload=rows, url=TIINGO_URL.format(ticker=t),
               fetched_at=datetime.now(), params={"startDate": start, "endDate": as_of.isoformat()})
    sp = fred.history("SP500", as_of - timedelta(days=366 * 6), as_of, store)
    mkt = pd.DataFrame({"Close": [float(v) for _, v in sp]}, index=pd.to_datetime([d for d, _ in sp]))
    # 研究时点前**最新**一条报价（审查 3.13：此前取第一条，账本里有多个报价期时可能是旧价）
    price = max((f for (k, _p), fs in ledger._facts.items() if k == "last_price"      # noqa: SLF001
                 for f in fs if f.as_of <= as_of), key=lambda f: f.as_of, default=None)
    return dict(quote=dict(source="ir-agent 账本（FMP → Tiingo）",
                           price=float(price.value) if price is not None else float(rows[-1]["close"])),
                px=close_frame(rows, "adjClose"), mkt=mkt.sort_index(),
                splits=splits_from_tiingo(rows))
