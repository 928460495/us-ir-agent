"""美股本司日线（算 β、还原拆股）与历史时点收盘（spec 2026-12-22-batch2 §5.1）。

    同一时点的存档 → Tiingo → FMP 复权价 → 新浪未复权价并还原拆股 → 报错

实测（NVDA、AAPL，5 年日频）三家算出的 β 相差不超过 0.001。新浪的「前复权」是加减法复权、早年价格为负，
不还原拆股则拆股日出现假暴跌，两者都不能用。行的形状与 Tiingo 日线相同：`date / close / adjClose / splitFactor`。
"""
from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import requests

from ir_agent.ledger import Fact, Method
from ir_agent.sources.edgar import normalize_ticker
from ir_agent.sources.us_quotes import TIINGO_URL, Quote, QuoteUnavailable, _env, _http, record_tiingo

FMP = "https://financialmodelingprep.com/stable/"
SINA = "https://finance.sina.com.cn/staticdata/us/{}"
SINA_FACTOR = "https://finance.sina.com.cn/us_stock/company/reinstatement/{}_qfq.js"
MIN_BARS = 250                       # 少于一年的日线算不出像样的 β：先试下一个来源
MAX_GAP_DAYS = 14                    # 最后一根离分析时点超过两周，就不是「当时」的行情
_JUMP = (0.55, 1.8)                  # 还原后相邻两日之比超出这个范围，多半是拆股因子错了


def _tiingo_rows(ticker: str, start: date, as_of: date, store) -> list[dict]:
    t = normalize_ticker(ticker).lower()
    url, params = TIINGO_URL.format(ticker=t), {"startDate": start.isoformat(), "endDate": as_of.isoformat()}
    headers = {"Authorization": f"Token {_env('TIINGO_API_KEY')}"}
    rows = _http(url, "Tiingo 日线", params=params, headers=headers, timeout=30)      # 6 年日线，慢代理下比报价慢
    record_tiingo(store, [ticker])
    if isinstance(rows, list) and rows:
        store.save(source="tiingo_daily_history", payload=rows, url=url, fetched_at=datetime.now(), params=params)
    return rows


def _fmp_get(path: str, what: str, ticker: str, **params):
    rows = _http(FMP + path, what, timeout=30, params={"symbol": normalize_ticker(ticker), **params, "apikey": _env("FMP_API_KEY")})
    if not isinstance(rows, list):
        raise QuoteUnavailable(f"{what}返回的不是列表")
    return rows


def _fmp_splits(ticker: str) -> list[tuple[str, float]]:
    return [(str(s["date"])[:10], float(s["numerator"]) / float(s["denominator"]))
            for s in _fmp_get("splits", "FMP 拆股", ticker) if s.get("numerator") and s.get("denominator")]


def _fmp_rows(ticker: str, start: date, as_of: date, store) -> list[dict]:
    span = {"from": start.isoformat(), "to": as_of.isoformat()}
    raw = _fmp_get("historical-price-eod/dividend-adjusted", "FMP 日线", ticker, **span)
    splits = dict(_fmp_splits(ticker))
    rows = [dict(date=str(r["date"])[:10], adjClose=float(r["adjClose"]), splitFactor=splits.get(str(r["date"])[:10], 1.0))
            for r in raw if r.get("adjClose")]
    if rows:
        store.save(source="fmp_history", payload=rows, url=FMP + "historical-price-eod/dividend-adjusted",
                   fetched_at=datetime.now(), params=span)
    return rows


def _sina_symbol(ticker: str) -> str:
    return normalize_ticker(ticker).replace("-", ".")


def _sina_factors(text: str) -> list[tuple[str, float]]:
    """复权因子（乘数部分），旧到新。文本是 `var X_qfq= {…}` 后跟一行注释。"""
    m = re.search(r"\{.*\}", text.split("\n", 1)[0])
    return sorted((str(x["d"])[:10], float(x["f"])) for x in json.loads(m.group(0))["data"]) if m else []


def _sina_raw(ticker: str) -> tuple[list[dict], list[tuple[str, float]]]:
    """新浪未复权日线与复权因子。日线是压缩文本，用 akshare 带的解码脚本在独立的 JS 沙箱里解。"""
    from akshare.stock.cons import zh_js_decode
    from py_mini_racer import MiniRacer

    sym, got = _sina_symbol(ticker), []
    for url in (SINA.format(sym), SINA_FACTOR.format(sym)):
        r = requests.get(url, timeout=30)
        if r.status_code != 200 or "=" not in r.text:
            raise QuoteUnavailable(f"没有 {sym} 的日线")
        got.append(r.text)
    js = MiniRacer()
    js.eval(zh_js_decode)
    bars = js.call("d", got[0].split("=", 1)[1].split(";")[0].replace('"', "").strip())
    return [dict(date=str(b["date"])[:10], close=float(b["close"])) for b in bars], _sina_factors(got[1])


def _sina_rows(ticker: str, start: date, as_of: date, store) -> list[dict]:
    bars, factors = _sina_raw(ticker)
    splits = {d: b / a for (_, a), (d, b) in zip(factors, factors[1:]) if a and abs(b / a - 1) > 1e-9}
    bars = [b for b in bars if start.isoformat() <= b["date"] <= as_of.isoformat() and b["close"] > 0]
    rows, k = [], 1.0
    for b in reversed(bars):                               # 从最近往前：越过一个拆股日，之前的价格就要除以比例
        rows.append(dict(date=b["date"], close=b["close"], adjClose=b["close"] / k, splitFactor=round(splits.get(b["date"], 1.0), 6)))
        k *= splits.get(b["date"], 1.0)
    rows.reverse()
    for a, b in zip(rows, rows[1:]):
        if not _JUMP[0] < b["adjClose"] / a["adjClose"] < _JUMP[1]:
            raise QuoteUnavailable(f"还原拆股后 {b['date']} 前后不连续（复权因子可能有误）")
    if rows:
        store.save(source="sina_us_daily", payload=rows, url=SINA.format(_sina_symbol(ticker)), fetched_at=datetime.now())
    return rows


def _try(name: str, fn) -> tuple[list[dict], str]:
    """(行, 失败原因)。异常只留类型 —— 文字可能带网址与 key。"""
    try:
        rows = fn()
    except QuoteUnavailable as e:
        return [], str(e) if str(e).startswith(name) else f"{name} {e}"
    except Exception as e:                                 # noqa: BLE001 —— 上游异常五花八门
        return [], f"{name} 取数出错（{type(e).__name__}）"
    return (rows, "") if isinstance(rows, list) and rows else ([], f"{name} 日线为空")


def history(ticker: str, start: date, as_of: date, store) -> tuple[list[dict], str]:
    """(日线, 来源说明)。用了备用时说明以 ℹ 开头并写明前面为什么没用上。同一公司、同一时点只取一次。
    各家都不足 `MIN_BARS` 根（多半是新上市）时取最长的，不存档。"""
    root = getattr(store, "root", None)
    path = Path(root) / "_cache" / f"us_daily_{normalize_ticker(ticker)}_{as_of.isoformat()}.json" if root else None
    if path is not None and path.exists():
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            if d["rows"] and d["start"] <= start.isoformat():
                return d["rows"], d["label"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
    why: list[str] = []
    best: tuple[list[dict], str] = ([], "")
    for name, label, fn in (("Tiingo", "Tiingo 复权价", _tiingo_rows), ("FMP", "FMP 复权价", _fmp_rows),
                            ("新浪", "新浪未复权价还原拆股，未含分红", _sina_rows)):
        rows, bad = _try(name, lambda: fn(ticker, start, as_of, store))
        rows = sorted((r for r in rows if str(r.get("date", ""))[:10] <= as_of.isoformat()), key=lambda r: r["date"])
        if rows and (as_of - date.fromisoformat(rows[-1]["date"][:10])).days > MAX_GAP_DAYS:
            rows, bad = [], f"{name} 日线停在 {rows[-1]['date'][:10]}"
        if not rows:
            why.append(bad or f"{name} 日线为空")
            continue
        if len(rows) < MIN_BARS:
            why.append(f"{name} 只有 {len(rows)} 根")
            best = max(best, (rows, label), key=lambda x: len(x[0]))
            continue
        if why:
            label = f"ℹ {label}（{'；'.join(why)}）"
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(dict(start=start.isoformat(), label=label, rows=rows), ensure_ascii=False), encoding="utf-8")
        return rows, label
    if best[0]:
        return best[0], f"ℹ {best[1]}（{'；'.join(why)}；取最长的一份，可能是新上市）"
    raise QuoteUnavailable(f"{normalize_ticker(ticker)} 日线三个来源都取不到：" + "；".join(why))


def split_adjusted(shares: Fact, ticker: str, as_of: date, store) -> tuple[Fact | None, str]:
    """封面股数是申报日的口径。申报之后、分析时点之前拆过股，就给出拆股后的股数 —— 否则拆股后的价格乘拆股前的
    股数，市值差整个拆股倍数。返回 (调整后的事实 | None, 说明)。"""
    try:
        rows, _ = history(ticker, as_of - timedelta(days=366 * 6), as_of, store)
    except QuoteUnavailable:
        return None, "日线取不到，没能核对最近一次股数申报之后有没有拆股"
    k, last = Decimal(1), None
    for r in rows:
        day, f = date.fromisoformat(str(r["date"])[:10]), r.get("splitFactor")
        if shares.as_of < day <= as_of and f and float(f) != 1:
            k, last = k * Decimal(str(f)), day
    if last is None:
        return None, ""
    return replace(shares, value=shares.value * k, period=last.isoformat(), as_of=last, method=Method.COMPUTED,
                   derived_from=(f"shares_outstanding@{shares.period}",)), (
        f"最近一次股数申报（{shares.as_of.isoformat()}）之后于 {last.isoformat()} 拆股，股数已乘 {k.normalize():f} 倍")


# ── 某个时点的收盘（不复权：要与当时的在外股数相乘） ──
def _last(rows: list[dict], as_of: date, name: str) -> dict:
    seen = [r for r in rows if str(r["date"])[:10] <= as_of.isoformat() and r.get("close")]
    row = max(seen, key=lambda r: r["date"], default=None)
    if row is None or (as_of - date.fromisoformat(str(row["date"])[:10])).days > MAX_GAP_DAYS:
        raise QuoteUnavailable(f"{name}没有 {as_of} 前后的收盘")
    return row


def fmp_close(ticker: str, store, as_of: date, today: date) -> Quote:
    """FMP 的收盘已按之后的拆股调整过，乘回去才是当时的价格。"""
    what = "historical-price-eod/full"
    row = _last(_fmp_get(what, "FMP 日线", ticker, **{"from": (as_of - timedelta(days=MAX_GAP_DAYS)).isoformat(),
                                                       "to": as_of.isoformat()}), as_of, "FMP ")
    day, k = str(row["date"])[:10], Decimal(1)
    for d, ratio in _fmp_splits(ticker):
        if day < d <= today.isoformat():
            k *= Decimal(str(ratio))
    sid = store.save(source="fmp_hist", payload=dict(row, split_after=str(k)), url=FMP + what, fetched_at=datetime.now())
    return Quote(price=Decimal(str(row["close"])) * k, as_of=date.fromisoformat(day), source="fmp_hist", source_id=sid)


def sina_close(ticker: str, store, as_of: date) -> Quote:
    try:
        bars, _ = _sina_raw(ticker)
    except QuoteUnavailable:
        raise
    except Exception as e:                                 # noqa: BLE001
        raise QuoteUnavailable(f"新浪日线取数出错（{type(e).__name__}）") from None
    row = _last(bars, as_of, "新浪")
    sid = store.save(source="sina_us", payload=row, url=SINA.format(_sina_symbol(ticker)), fetched_at=datetime.now())
    return Quote(price=Decimal(str(row["close"])), as_of=date.fromisoformat(row["date"]), source="sina_us", source_id=sid)
