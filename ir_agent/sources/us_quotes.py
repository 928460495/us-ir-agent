"""美股行情与市值。

主源 FMP `/stable/quote`；FMP 不可用（缺 key、标的不在免费档范围）时退到 Tiingo 日终收盘价，再退到
FMP 历史价、新浪日线（见 `us_daily`）。同业批量报价：Tiingo IEX，失败或将超出每月额度时整批改用腾讯。
都不可用就报错 —— 不拿缓存里的旧价顶替，谎称有价格比没有价格更危险。
不用 Stooq：其下载接口已改为浏览器 JS 验证页（2026-10-25 实测），程序取不到，也不应绕过。

**市值 = 收盘价 × EDGAR 在外股数**（时点内可见的最新一期）。FMP 的 marketCap 只作核对，
相差超过 2% 记为不一致 —— 股数口径（是否含多类股、回购是否已注销）是常见病因。
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import requests

from ir_agent.ledger import Fact, Method
from ir_agent.periods_spot import spot_period
from ir_agent.sources.edgar import normalize_ticker

FMP_QUOTE_URL = "https://financialmodelingprep.com/stable/quote"
TIINGO_URL = "https://api.tiingo.com/tiingo/daily/{ticker}/prices"
IEX_URL = "https://api.tiingo.com/iex"
IEX_BATCH = 100
TIMEOUT = 20
CAP_TOLERANCE = Decimal("0.02")
SHARES_MAX_AGE_DAYS = 400      # 封面股数每份 10-Q / 10-K 都报；超过一年没更新就不可信
_NY = ZoneInfo("America/New_York")


class QuoteUnavailable(Exception):
    """行情取不到。"""


@dataclass(frozen=True)
class Quote:
    price: Decimal
    as_of: date
    source: str
    source_id: str
    market_cap: Decimal | None = None       # 仅 FMP 提供，用于核对
    prev_close: Decimal | None = None       # 仅批量报价提供：报价日的前一个交易日收盘


@dataclass(frozen=True)
class CapCheck:
    status: str                              # "一致" | "不一致" | "不可用"
    rel_diff: Decimal | None = None


def _env(name: str) -> str:
    v = os.environ.get(name, "").strip()
    if not v:
        raise QuoteUnavailable(f"行情不可用：未设置 {name}")
    return v


def _http(url: str, what: str, timeout: int = TIMEOUT, **kw):
    try:
        r = requests.get(url, timeout=timeout, **kw)
    except requests.RequestException as e:   # 异常文本可能带 key，不透传
        raise QuoteUnavailable(f"{what} 网络错误 {e.__class__.__name__}") from None
    if r.status_code != 200:
        raise QuoteUnavailable(f"{what} HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError:                       # 200 但返回网页
        raise QuoteUnavailable(f"{what} 返回的不是数据") from None


# ── Tiingo 用量：免费档每月 500 个不同代码（2026-12 到 22 日已用 451） ──
TIINGO_LIMIT, TIINGO_WARN, TIINGO_INFO = 500, 450, 400


def _usage_path(store, day: date):
    from pathlib import Path
    root = getattr(store, "root", None)
    return Path(root) / "_cache" / f"tiingo_usage_{day:%Y-%m}.json" if root else None


def tiingo_used(store) -> set[str]:
    """本项目本月向 Tiingo 要过的代码。首次从当月快照补齐。同一个 key 用在别处的不在内，所以会偏低。"""
    import json

    today = date.today()
    p = _usage_path(store, today)
    if p is None:
        return set()
    try:
        return set(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    used: set[str] = set()
    for f in p.parent.parent.glob(f"tiingo_*_{today:%Y%m}*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        used |= {t.upper() for t in str((d.get("params") or {}).get("tickers") or "").split(",") if t}
        if "/daily/" in str(d.get("url")):
            used.add(str(d["url"]).split("/daily/")[1].split("/")[0].upper())
    return used


def record_tiingo(store, tickers: Iterable[str]) -> None:
    """请求成功后才记。"""
    import json

    p = _usage_path(store, date.today())
    if p is None:
        return
    used = tiingo_used(store) | {normalize_ticker(t) for t in tickers}
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{os.getpid()}.tmp")           # 先写临时文件再替换：同时跑两家公司时不会读到半截
    tmp.write_text(json.dumps(sorted(used)), encoding="utf-8")
    tmp.replace(p)


def _fmp_quote(ticker: str, store) -> Quote:
    t = normalize_ticker(ticker)
    body = _http(FMP_QUOTE_URL, "FMP 报价", params={"symbol": t, "apikey": _env("FMP_API_KEY")})
    if not isinstance(body, list) or not body or body[0].get("price") is None:
        raise QuoteUnavailable(f"FMP 报价为空（{t}）")
    q = body[0]
    sid = store.save(source="fmp_quote", payload=body, url=FMP_QUOTE_URL,
                     fetched_at=datetime.now(), params={"symbol": t})
    as_of = datetime.fromtimestamp(int(q["timestamp"]), tz=timezone.utc).date()
    cap = q.get("marketCap")
    return Quote(price=Decimal(str(q["price"])), as_of=as_of, source="fmp", source_id=sid,
                 market_cap=Decimal(str(cap)) if cap is not None else None)


def _tiingo_close(ticker: str, store, as_of: date | None = None) -> Quote:
    """Tiingo 日终收盘。给了 `as_of` 时取 ≤ as_of 的最后一个交易日（周末、节假日退到之前一天）——
    后续阶段隔天运行时用分析时点当日的价，不用今天的价（PLTR 2026-11-16）。"""
    t = normalize_ticker(ticker).lower()
    url = TIINGO_URL.format(ticker=t)
    kw: dict = {"headers": {"Authorization": f"Token {_env('TIINGO_API_KEY')}",
                            "Content-Type": "application/json"}}
    params = None
    if as_of is not None:
        params = {"startDate": (as_of - timedelta(days=14)).isoformat(), "endDate": as_of.isoformat()}
        kw["params"] = params
    body = _http(url, "Tiingo 日线", **kw)
    record_tiingo(store, [ticker])
    if isinstance(body, list) and as_of is not None:
        body = [r for r in body if str(r.get("date", ""))[:10] <= as_of.isoformat()]
    if not isinstance(body, list) or not body or body[-1].get("close") is None:
        raise QuoteUnavailable(f"Tiingo 日线为空（{t}）")
    last = body[-1]
    sid = store.save(source="tiingo_daily", payload=body, url=url, fetched_at=datetime.now(),
                     params=params)
    return Quote(price=Decimal(str(last["close"])), as_of=date.fromisoformat(last["date"][:10]),
                 source="tiingo", source_id=sid)


def quote_sources(ticker: str, as_of: date, today: date | None = None):
    """本司行情的取数顺序。分析时点早于「今天 − 1 天」时只取当日收盘（Tiingo → FMP 历史价 → 新浪）：FMP 实时报价
    的时间戳晚于分析时点，会被时点守卫整段剔除（相对估值、市值核对随之失效）。留 1 天是时区差。"""
    from ir_agent.sources import us_daily

    today = today or date.today()
    tiingo = ("tiingo", lambda t, store: _tiingo_close(t, store, as_of=as_of))
    sina = ("sina_us", lambda t, store: us_daily.sina_close(t, store, as_of))
    if as_of < today - timedelta(days=1):
        return [tiingo, ("fmp_hist", lambda t, store: us_daily.fmp_close(t, store, as_of, today)), sina]

    def fmp_guarded(t, store):
        # 「今天 − 1」那一天：美股开盘后 FMP 报价日已是今天、晚于分析时点 —— 算不可用，退回 Tiingo
        #（终审 I3a：PLTR 分析时点 11-15、11-16 开盘后跑，FMP 报价被时点守卫剔除，resolve 不会自己退回）
        q = _fmp_quote(t, store)
        if q.as_of > as_of:
            raise QuoteUnavailable(f"FMP 报价日 {q.as_of} 晚于分析时点 {as_of}")
        return q
    return [("fmp_quote", fmp_guarded), tiingo, sina]


PARTIAL = "⚠ 同业报价没取全"                # 带这句开头的结果不存档，下一阶段整批重取


def _pos(v) -> Decimal | None:
    try:
        d = Decimal(str(v))
    except ArithmeticError:
        return None
    return d if d > 0 else None


TENCENT_URL = "https://qt.gtimg.cn/q="
TENCENT_BATCH = 60


def _tencent_text(url: str) -> str:
    try:
        r = requests.get(url, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise QuoteUnavailable(f"腾讯批量网络错误 {e.__class__.__name__}") from None
    if r.status_code != 200:
        raise QuoteUnavailable(f"腾讯批量 HTTP {r.status_code}")
    r.encoding = "gbk"
    return r.text


def _peer_quotes_tencent(tickers: list[str], store) -> tuple[dict[str, Quote], list[str]]:
    """腾讯美股批量报价（只有当前价；报价时间是纽约时间）。取不到的逐只留说明。"""
    got: dict[str, Quote] = {}
    notes: list[str] = []
    syms = [normalize_ticker(t) for t in tickers]
    for i in range(0, len(syms), TENCENT_BATCH):
        chunk = syms[i:i + TENCENT_BATCH]
        url = TENCENT_URL + ",".join("us" + t.replace("-", ".") for t in chunk)
        try:
            text = _tencent_text(url)
        except QuoteUnavailable as e:
            if not any(n.startswith(PARTIAL) for n in notes):
                notes.append(f"{PARTIAL}（{e}）")
            notes += [f"{t}：{e}" for t in chunk]
            continue
        sid = store.save(source="tencent_us", payload={"raw": text}, url=url, fetched_at=datetime.now())
        rows = {}
        for line in text.splitlines():
            f = line.split('="', 1)[-1].split("~")
            if len(f) > 35:
                rows[f[2].rsplit(".", 1)[0].replace(".", "-").upper()] = f          # NVDA.OQ、BRK.B.N
        for t in chunk:
            f = rows.get(t)
            try:
                px, day = Decimal(f[3]), date.fromisoformat(f[30][:10])
                if px <= 0 or f[35] != "USD":
                    raise ValueError
            except (TypeError, ValueError, ArithmeticError):
                notes.append(f"{t}：腾讯没有有效价格（可能停牌或退市）")
                continue
            got[t] = Quote(price=px, as_of=day, source="tencent_us", source_id=sid, prev_close=_pos(f[4]))
    return got, notes


def fetch_peer_quotes(tickers: list[str], store) -> tuple[dict[str, Quote], list[str]]:
    """全行业同业的价格：Tiingo 批量；有一批取不到、没有 key、或会让本月超过额度时，**整批**改用腾讯 ——
    同一批里不混用两个来源。两边都不行就给取到较多的那份，缺的逐只说明。"""
    used = tiingo_used(store)
    after = len(used | {normalize_ticker(t) for t in tickers})
    usage = f"Tiingo 本月已用 {len(used)} 个代码，加上本次 {after} 个（免费档每月 {TIINGO_LIMIT} 个，只统计本项目）"
    if after > TIINGO_LIMIT:
        got, notes = _peer_quotes_tencent(tickers, store)
        return got, [f"⚠ {usage}，会超额，同业报价整批改用腾讯"] + notes
    head = [f"{'⚠' if after >= TIINGO_WARN else 'ℹ'} {usage}"] if after >= TIINGO_INFO else []
    try:
        got, notes, failed = _peer_quotes_tiingo(tickers, store)
    except QuoteUnavailable as e:
        got, notes, failed = {}, [f"同业报价：{e}"], str(e)
    if not got and tickers:
        failed = failed or "Tiingo IEX 一只都没返回"
    if not failed:
        return got, head + notes
    alt, alt_notes = _peer_quotes_tencent(tickers, store)
    if len(alt) >= len(got):
        return alt, head + [f"ℹ 同业报价整批改用腾讯（{failed}）"] + alt_notes
    return got, head + [f"{PARTIAL}（{failed}；腾讯取到的更少）"] + notes


def _peer_quotes_tiingo(tickers: list[str], store) -> tuple[dict[str, Quote], list[str], str]:
    """Tiingo IEX 批量接口，每批 IEX_BATCH 只，一次请求。返回 (报价, 说明, 整批失败的原因)。

    逐只取日线要几十上百次请求，免费档扛不住；IEX 批量收盘后的 `tngoLast` 与日线 `close`
    逐只相等（2026-10-26 实测六只）。**只有当前价** —— 回测时点由调用方按报价日剔除。
    报价日按纽约时区换算（收盘 16:00 ET 即 UTC 20:00 / 21:00，UTC 凌晨的时间戳仍属前一交易日）。
    """
    key = _env("TIINGO_API_KEY")
    got: dict[str, Quote] = {}
    notes: list[str] = []
    failed = ""
    syms = [normalize_ticker(t) for t in tickers]
    for i in range(0, len(syms), IEX_BATCH):
        chunk = syms[i:i + IEX_BATCH]
        params = {"tickers": ",".join(t.lower() for t in chunk)}
        try:
            body = _http(IEX_URL, "Tiingo IEX 批量", params=params,
                         headers={"Authorization": f"Token {key}"})
        except QuoteUnavailable as e:
            failed = str(e)
            notes += [f"{t}：{e}" for t in chunk]
            continue
        if not isinstance(body, list):
            failed = "Tiingo IEX 批量返回非列表"
            notes += [f"{t}：{failed}" for t in chunk]
            continue
        record_tiingo(store, chunk)
        sid = store.save(source="tiingo_iex_batch", payload=body, url=IEX_URL,
                         fetched_at=datetime.now(), params=params)
        rows = {str(r.get("ticker", "")).upper(): r for r in body}
        for t in chunk:
            r = rows.get(t)
            if r is None:
                notes.append(f"{t}：Tiingo IEX 未返回（可能停牌、退市或不在 IEX 覆盖内）")
                continue
            px, ts = r.get("tngoLast"), r.get("timestamp")
            if px is None or Decimal(str(px)) <= 0 or not ts:
                notes.append(f"{t}：Tiingo IEX 无有效价格")
                continue
            day = datetime.fromisoformat(ts).astimezone(_NY).date()
            got[t] = Quote(price=Decimal(str(px)), as_of=day, source="tiingo_iex", source_id=sid,
                           prev_close=_pos(r.get("prevClose")))
    return got, notes, failed


def _peer_cache_path(store, as_of: date):
    from pathlib import Path
    return Path(store.root) / "_cache" / f"peer_quotes_{as_of.isoformat()}.json"


def _asof_quotes(got: dict[str, Quote], as_of: date) -> tuple[dict[str, Quote], list[str]]:
    """批量接口只有当前价。报价日晚于分析时点时：只晚一个交易日就用昨收（正是分析时点的收盘），再晚就不用 ——
    那是分析时点看不到的价格。"""
    from dataclasses import replace

    out, late = {}, []
    for t, q in got.items():
        if q.as_of <= as_of:
            out[t] = q
            continue
        prev = q.as_of - timedelta(days=1)
        while prev.weekday() > 4:
            prev -= timedelta(days=1)
        if prev <= as_of and q.prev_close:
            out[t] = replace(q, price=q.prev_close, as_of=prev)
        else:
            late.append(t)
    return out, ([f"⚠ {len(late)} 只同业的报价日晚于分析时点 {as_of.isoformat()}（批量接口只有当前价），不用："
                  + "、".join(late[:8]) + ("…" if len(late) > 8 else "")] if late else [])


def fetch_peer_quotes_cached(tickers: list[str], store, as_of: date) -> tuple[dict[str, Quote], list[str]]:
    """同业行情按分析时点落盘、后续阶段读回（用户 2026-11-17 选方案 C）。

    IEX 批量只有当天价；第②–④步隔天运行时报价日与本司的分析时点收盘对不上，同业全被剔除。同一分析时点
    第一次取到的行情（通常是第①步）存进索引，之后读回、不再联网；名单里多出的同业才补取。"""
    import json

    p = _peer_cache_path(store, as_of)
    cached: dict[str, Quote] = {}
    if p.exists():
        try:
            for t, v in json.loads(p.read_text(encoding="utf-8")).items():
                cached[t] = Quote(price=Decimal(v["price"]), as_of=date.fromisoformat(v["as_of"]),
                                  source=v.get("source", "tiingo_iex"), source_id=v.get("source_id", ""))
        except (OSError, ValueError, KeyError):
            cached = {}
        cached = {t: q for t, q in cached.items() if q.as_of <= as_of}
    want = [normalize_ticker(t) for t in tickers]
    missing = [t for t in want if t not in cached]
    notes: list[str] = []
    if cached:
        notes.append(f"同业行情读回分析时点 {as_of.isoformat()} 首次取数时落盘的 {len(cached)} 只"
                     "（同一分析时点各阶段用同一份价格）")
    if missing:
        got, n2 = fetch_peer_quotes(missing, store)
        notes += n2
        got, late = _asof_quotes(got, as_of)
        notes += late
        cached.update(got)
    if missing and got and not any(n.startswith(PARTIAL) for n in notes):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({t: {"price": str(q.price), "as_of": q.as_of.isoformat(), "source": q.source,
                                     "source_id": q.source_id} for t, q in cached.items()},
                                ensure_ascii=False), encoding="utf-8")
    out = {t: cached[t] for t in want if t in cached}
    # 存档是同一天各家公司共用的，来源可能不同：只留家数多的那个来源（一样多时留先存的），各步结果相同
    by_src: dict[str, list[str]] = {}
    for t in cached:
        if t in out:
            by_src.setdefault(cached[t].source, []).append(t)
    if len(by_src) > 1:
        keep = max(by_src, key=lambda s: len(by_src[s]))
        odd = [t for t in out if out[t].source != keep]
        notes.append(f"ℹ {len(odd)} 只同业的报价来源与其余不同，不混用，本轮不计：{'、'.join(odd[:8])}{'…' if len(odd) > 8 else ''}")
        out = {t: q for t, q in out.items() if t not in odd}
    return out, notes


def _company_cache_path(store, ticker: str, as_of: date):
    from pathlib import Path
    return Path(store.root) / "_cache" / f"company_quote_{normalize_ticker(ticker)}_{as_of.isoformat()}.json"


def _read_company_cache(store, ticker: str, as_of: date) -> dict[str, Quote]:
    """读本司行情存档。读不到、解析不了、或有报价日晚于分析时点的 —— 一律当作没有存档。"""
    import json

    p = _company_cache_path(store, ticker, as_of)
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        out = {n: Quote(price=Decimal(v["price"]), as_of=date.fromisoformat(v["as_of"]),
                        source=v["source"], source_id=v.get("source_id", ""),
                        market_cap=Decimal(v["market_cap"]) if v.get("market_cap") is not None else None)
               for n, v in raw.items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        return {}
    if not out or any(q.as_of > as_of for q in out.values()):
        return {}
    return out


def _write_company_cache(store, ticker: str, as_of: date, got: dict[str, Quote]) -> None:
    import json

    p = _company_cache_path(store, ticker, as_of)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({n: {"price": str(q.price), "as_of": q.as_of.isoformat(), "source": q.source,
                                 "source_id": q.source_id,
                                 "market_cap": str(q.market_cap) if q.market_cap is not None else None}
                             for n, q in got.items()}, ensure_ascii=False), encoding="utf-8")


def quote_sources_cached(ticker: str, as_of: date, store, today: date | None = None):
    """本司行情按分析时点存档、各阶段回放（用户 2026-12-02 选方案 1）。

    同业行情只在第一次取数时（通常是第①步）按分析时点缓存（`fetch_peer_quotes_cached`），本司此前每个阶段
    都重新取：NVDA-1127 三道门看到 149.30、147.33、150.49 三个价，跨过一个美股交易日同业就全被剔除。
    现在本司也在第一次取数时存档，之后**按存档里的来源与顺序**回放、不联网 —— 不随「今天」改走别的来源，
    交叉核对的结果也与第一次相同。取失败的来源不存，回放时就没有它。

    返回形状与 `quote_sources` 相同，可以直接交给 `resolve.resolve`。"""
    cached = _read_company_cache(store, ticker, as_of)
    if cached:
        return [(n, (lambda q: (lambda t, st: q))(q)) for n, q in cached.items()]

    got: dict[str, Quote] = {}

    def wrap(name, fetch):
        def f(t, st):
            q = fetch(t, st)                 # 失败照常抛错，不写存档
            got[name] = q
            _write_company_cache(store, ticker, as_of, got)
            return q
        return f
    return [(n, wrap(n, fetch)) for n, fetch in quote_sources(ticker, as_of, today)]


def company_quote_cache_note(ticker: str, as_of: date, store) -> str:
    """有可用存档时的说明（调用方在取价**之前**问：有存档就是回放）。没有存档返回空串。"""
    cached = _read_company_cache(store, ticker, as_of)
    if not cached:
        return ""
    day = max(q.as_of for q in cached.values())
    return (f"本司行情读回分析时点 {as_of.isoformat()} 首次取数时的存档（报价日 {day.isoformat()}，"
            "各阶段用同一价格）")


def latest_shares(facts: Iterable[Fact], as_of: date) -> tuple[Fact | None, str]:
    """时点内可见的最新一期在外股数（封面数），以及取不到时的原因。

    联网验收: BRK-B 最新一条封面股数是 2011 年的、GOOGL 一条都没有 —— 多类股公司按类别
    申报，companyfacts 不含分维度事实。拿陈旧股数乘今天的股价会静默算错市值，宁可不算。
    """
    seen = [f for f in facts if f.key == "shares_outstanding" and f.as_of <= as_of]
    if not seen:
        return None, ("EDGAR 无封面在外股数（多类股公司按类别申报时 companyfacts 不含该数），"
                      "不计算市值。")
    f = max(seen, key=lambda f: f.as_of)
    if (as_of - f.as_of).days > SHARES_MAX_AGE_DAYS:
        return None, (f"EDGAR 封面在外股数最新一条申报于 {f.as_of.isoformat()}，已超过一年"
                      "（多见于多类股公司），不计算市值。")
    return f, ""


def peer_market_cap(book_facts: list[Fact], q: Quote, as_of: date) -> tuple[Decimal | None, str]:
    """同业市值 = IEX 价 × 时点内最新封面股数；股数规则与本司同一（latest_shares）。"""
    sh, why = latest_shares(book_facts, as_of)
    return (q.price * sh.value, "") if sh is not None else (None, why)


def build_quote_facts(q: Quote, shares: Fact | None) -> list[Fact]:
    """行情是即期量，period 用报价日。没有股数就只出股价 —— 不编市值。"""
    sp = spot_period(q.as_of)
    out = [Fact(key="last_price", value=q.price, unit="美元", currency="USD", period=sp,
                as_of=q.as_of, source_id=q.source_id, method=Method.REPORTED)]
    if shares is not None:
        out.append(Fact(key="market_cap", value=q.price * shares.value, unit="美元",
                        currency="USD", period=sp, as_of=max(q.as_of, shares.as_of),
                        source_id=q.source_id, method=Method.COMPUTED,
                        derived_from=(f"last_price@{sp}", f"shares_outstanding@{shares.period}")))
    return out


def compare_cap(ours: Decimal, fmp_cap: Decimal | None) -> CapCheck:
    if fmp_cap is None or ours == 0:
        return CapCheck("不可用")
    rel = abs(fmp_cap - ours) / abs(ours)
    return CapCheck("不一致" if rel > CAP_TOLERANCE else "一致", rel)


def fetch_quote_us(ticker: str, store, shares: Fact | None = None,
                   notes: list[str] | None = None) -> list[Fact]:
    notes = notes if notes is not None else []
    errors = []
    for fetch in (_fmp_quote, _tiingo_close):
        try:
            q = fetch(ticker, store)
            break
        except QuoteUnavailable as e:
            errors.append(str(e))
    else:
        raise QuoteUnavailable(f"{ticker} 行情两源均不可用：" + "；".join(errors))
    notes.extend(f"行情降级：{e}" for e in errors)

    facts = build_quote_facts(q, shares)
    cap = next((f.value for f in facts if f.key == "market_cap"), None)
    if cap is not None:
        chk = compare_cap(cap, q.market_cap)
        if chk.status == "不一致":
            notes.append(f"市值核对不一致：股价×EDGAR 股数 {cap} vs FMP {q.market_cap}"
                         f"（相对差 {chk.rel_diff:.2%}）")
        elif chk.status == "不可用":
            notes.append("市值核对不可用：行情源未提供市值（Tiingo 兜底时没有 FMP 市值）")
    return facts
