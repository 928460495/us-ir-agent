"""美股行情备用与 Tiingo 用量（spec 2026-12-22-batch2 §5）：任何一个来源停掉，估值仍能出。不联网。"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal as D

import pytest

from ir_agent import dcf_data_us as M
from ir_agent.sources import us_daily as U
from ir_agent.sources import us_quotes as Q
from ir_agent.sources.snapshot import SnapshotStore

AS_OF = date(2026, 12, 21)
START = AS_OF - timedelta(days=366 * 6)
KEY = "秘密钥匙"
SPLIT = "2026-06-10"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("TIINGO_API_KEY", KEY)
    monkeypatch.setenv("FMP_API_KEY", KEY)
    return SnapshotStore(tmp_path)


def _days():
    d = date(2026, 1, 2)
    while d <= AS_OF:
        if d.weekday() < 5:
            yield d.isoformat()
        d += timedelta(days=1)


def _tiingo():
    """10 拆 1：拆股前收盘约 1000，之后约 100；复权价连续。"""
    return [dict(date=d + "T00:00:00.000Z", close=1000.0 if d < SPLIT else 100.0, adjClose=100.0,
                 splitFactor=10.0 if d == SPLIT else 1.0) for d in _days()]


def _down(*a, **k):
    raise Q.QuoteUnavailable("HTTP 500")


def _fmp(url, what, **kw):
    if "splits" in url:
        return [dict(symbol="NVDA", date=SPLIT, numerator=10, denominator=1), dict(symbol="NVDA", date="2030-01-01", numerator=2, denominator=1)]
    return [dict(symbol="NVDA", date=d, adjClose=100.0, close=100.0) for d in reversed(list(_days()))]


def _sina(ticker):
    return ([dict(date=d, close=1000.0 if d < SPLIT else 100.0) for d in _days()],
            [("1970-01-01", 0.1), (SPLIT, 1.0), ("2026-09-10", 1.0)])


def _chain(monkeypatch, tiingo=None, fmp=None, sina=None):
    monkeypatch.setattr(U, "_tiingo_rows", tiingo or _down)
    monkeypatch.setattr(U, "_http", fmp or _down)
    monkeypatch.setattr(U, "_sina_raw", sina or _down)


@pytest.mark.parametrize("kw,src,say", [
    (dict(tiingo=lambda *a: _tiingo()), "Tiingo 复权价", ""),
    (dict(fmp=_fmp), "FMP 复权价", "Tiingo"),
    (dict(sina=_sina), "新浪未复权价", "未含分红")])
def test_日线三级依次退_序列连续且拆股一致(monkeypatch, store, kw, src, say):
    _chain(monkeypatch, **kw)
    rows, label = U.history("NVDA", START, AS_OF, store)
    adj = [r["adjClose"] for r in rows]
    assert len(rows) == len(list(_days())) and all(0.9 < b / a < 1.1 for a, b in zip(adj, adj[1:]))
    assert M.splits_from_tiingo(rows) == [(SPLIT, 10.0)]
    assert src in label and say in label and label.startswith("ℹ") is bool(say)


def test_三级都失败时报错_不含key(monkeypatch, store):
    _chain(monkeypatch)
    with pytest.raises(Q.QuoteUnavailable) as e:
        U.history("NVDA", START, AS_OF, store)
    assert all(x in str(e.value) for x in ("Tiingo", "FMP", "新浪")) and KEY not in str(e.value)


def test_同一时点第二次运行不联网_失败不存(monkeypatch, store):
    _chain(monkeypatch)
    with pytest.raises(Q.QuoteUnavailable):
        U.history("NVDA", START, AS_OF, store)
    _chain(monkeypatch, fmp=_fmp)
    first = U.history("NVDA", START, AS_OF, store)
    _chain(monkeypatch)
    assert U.history("NVDA", START, AS_OF, store) == first


def test_日线停在很久以前的来源不用(monkeypatch, store):
    old = [r for r in _tiingo() if r["date"] < "2026-11-01"]
    _chain(monkeypatch, tiingo=lambda *a: old, fmp=_fmp)
    assert "FMP" in U.history("NVDA", START, AS_OF, store)[1]


def test_新浪拆股因子与价格对不上时不用(monkeypatch, store):
    """akshare 注明新浪有的代码复权因子是错的：还原后若不连续就当取不到。"""
    _chain(monkeypatch, sina=lambda t: (_sina(t)[0], [("1970-01-01", 1.0)]))
    with pytest.raises(Q.QuoteUnavailable, match="不连续"):
        U.history("NVDA", START, AS_OF, store)


def test_新浪原始文本的解析():
    txt = 'var BRK$B_qfq= {"total":2,"data":[{"d":"2024-06-10","f":"1","c":"0"},{"d":"1970-01-01","f":"0.1","c":"0"}]}\n/* xx */'
    assert U._sina_factors(txt) == [("1970-01-01", 0.1), ("2024-06-10", 1.0)]
    assert U._sina_symbol("BRK-B") == "BRK.B"


# ── 本司历史时点收盘 ──
def test_历史时点收盘依次退到FMP与新浪(monkeypatch, store):
    names = [n for n, _ in Q.quote_sources("NVDA", date(2026, 6, 5), today=date(2026, 12, 22))]
    assert names == ["tiingo", "fmp_hist", "sina_us"]
    monkeypatch.setattr(U, "_http", _fmp)
    monkeypatch.setattr(U, "_sina_raw", _sina)
    for n, f in Q.quote_sources("NVDA", date(2026, 6, 6), today=date(2026, 12, 22))[1:]:
        q = f("NVDA", store)
        # 6 月 5 日在拆股之前：FMP 给的是拆股后口径 100，要乘回 10 × 2030 年那次不算（还没发生）
        assert q.price == D(1000) and q.as_of == date(2026, 6, 5) and q.source == n and q.source_id


# ── 同业 ──
def _iex(monkeypatch, status=200, seen=None):
    class R:
        def __init__(self, ts): self.ts, self.status_code = ts, status
        def json(self): return [dict(ticker=t.upper(), tngoLast=10.0, timestamp="2026-12-21T21:00:00+00:00") for t in self.ts]

    def get(url, params=None, headers=None, timeout=None):
        if seen is not None:
            seen.append(params)
        return R(params["tickers"].split(","))
    monkeypatch.setattr(Q.requests, "get", get)


def _tx(monkeypatch):
    seen = []

    def text(url):
        seen.append(url)
        out = []
        for s in url.split("q=")[1].split(","):
            f = [""] * 40
            f[0], f[2], f[3], f[30], f[35] = "200", s[2:] + ".OQ", "11.5", "2026-12-21 16:00:01", "USD"
            out.append(f'v_{s}="{"~".join(f)}";' if s != "usT9" else 'v_pv_none_match="1";')
        return "\n".join(out)
    monkeypatch.setattr(Q, "_tencent_text", text)
    return seen


def test_同业Tiingo有一批失败就整批改用腾讯_不混用(monkeypatch, store):
    _iex(monkeypatch, status=500)
    urls = _tx(monkeypatch)
    got, notes = Q.fetch_peer_quotes([f"T{i}" for i in range(150)] + ["BRK-B"], store)
    assert {q.source for q in got.values()} == {"tencent_us"} and "T9" not in got and len(got) == 150
    assert got["BRK-B"].price == D("11.5") and got["BRK-B"].as_of == AS_OF and "usBRK.B" in "".join(urls)
    assert any(n.startswith("ℹ") and "腾讯" in n for n in notes) and any(n.startswith("T9：") for n in notes)


def test_同业没有Tiingo钥匙也能取(monkeypatch, store):
    monkeypatch.delenv("TIINGO_API_KEY")
    _tx(monkeypatch)
    assert Q.fetch_peer_quotes(["AAPL"], store)[0]["AAPL"].source == "tencent_us"


def _used(store, n):
    p = Q._usage_path(store, date.today())
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps([f"X{i}" for i in range(n)]), encoding="utf-8")


@pytest.mark.parametrize("used,mark,src", [(100, None, "tiingo_iex"), (398, "ℹ", "tiingo_iex"), (448, "⚠", "tiingo_iex"),
                                           (499, "⚠", "tencent_us")])
def test_用量提醒与超额整批换源(monkeypatch, store, used, mark, src):
    _used(store, used)
    seen = []
    _iex(monkeypatch, seen=seen)
    _tx(monkeypatch)
    got, notes = Q.fetch_peer_quotes(["AAA", "BBB"], store)
    assert {q.source for q in got.values()} == {src} and bool(seen) is (src == "tiingo_iex")
    hit = [n for n in notes if "Tiingo 本月" in n]
    assert (hit == []) if mark is None else (len(hit) == 1 and hit[0].startswith(mark))
    assert len(Q.tiingo_used(store)) == used + (2 if src == "tiingo_iex" else 0)


def test_已用过的代码不重复计(monkeypatch, store):
    _used(store, 499)
    _iex(monkeypatch)
    assert Q.fetch_peer_quotes(["X1", "X2"], store)[0]["X1"].source == "tiingo_iex"


def test_首次从当月快照补齐用量(store):
    now = datetime.now()
    store.save("tiingo_iex_batch", [], Q.IEX_URL, now, params={"tickers": "aapl,msft"})
    store.save("tiingo_daily_history", [], Q.TIINGO_URL.format(ticker="nvda"), now)
    store.save("tiingo_iex_batch", [], Q.IEX_URL, datetime(2020, 1, 1), params={"tickers": "old"})
    assert Q.tiingo_used(store) == {"AAPL", "MSFT", "NVDA"}
