"""第二批代码审查的修复（2026-12-22）：美股行情部分。不联网。"""
from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from ir_agent.ledger import Fact, Method
from ir_agent.sources import us_daily as U
from ir_agent.sources import us_quotes as Q
from tests.test_us_price_backup import AS_OF, START, _chain, _fmp, _tiingo, store  # noqa: F401


def _iex(monkeypatch, bad=lambda ts: False, day="2026-12-21", rows=None):
    n = []

    def get(url, params=None, headers=None, timeout=None):
        ts = params["tickers"].split(",")
        n.append(ts)

        class R:
            status_code = 500 if bad(ts) else 200

            def json(self):
                return rows if rows is not None else [
                    dict(ticker=t.upper(), tngoLast=10.0, prevClose=9.0, timestamp=f"{day}T21:00:00+00:00") for t in ts]
        return R()
    monkeypatch.setattr(Q.requests, "get", get)
    return n


def _tx(monkeypatch, day="2026-12-21", down=False):
    n = []

    def text(url):
        n.append(url)
        if down:
            raise Q.QuoteUnavailable("腾讯批量 HTTP 500")
        out = []
        for s in url.split("q=")[1].split(","):
            f = [""] * 40
            f[2], f[3], f[4], f[30], f[35] = s[2:] + ".OQ", "11.5", "11.0", f"{day} 16:00:01", "USD"
            out.append(f'v_{s}="{"~".join(f)}";')
        return "\n".join(out)
    monkeypatch.setattr(Q, "_tencent_text", text)
    return n


# ── 2 晚于分析时点的同业报价 ──
@pytest.mark.parametrize("src,px", [("tiingo", "9.0"), ("tencent", "11.0")])
def test_同业报价晚一个交易日时改用昨收(monkeypatch, store, src, px):  # noqa: F811
    _iex(monkeypatch, bad=lambda ts: src == "tencent", day="2026-12-22")
    _tx(monkeypatch, day="2026-12-22")
    got, _ = Q.fetch_peer_quotes_cached(["AAA"], store, AS_OF)
    assert got["AAA"].price == D(px) and got["AAA"].as_of == AS_OF


def test_周一的报价对周末的分析时点_昨收是周五(monkeypatch, store):  # noqa: F811
    _iex(monkeypatch, day="2026-12-21")
    got, _ = Q.fetch_peer_quotes_cached(["AAA"], store, date(2026, 12, 20))
    assert got["AAA"].price == D("9.0") and got["AAA"].as_of == date(2026, 12, 18)


def test_同业报价晚得更多就不用也不存_并说明(monkeypatch, store):  # noqa: F811
    _iex(monkeypatch, day="2026-12-23")
    got, notes = Q.fetch_peer_quotes_cached(["AAA"], store, AS_OF)
    assert got == {} and any(n.startswith("⚠") and "晚于分析时点" in n for n in notes)
    assert not Q._peer_cache_path(store, AS_OF).exists()


def test_旧存档里晚于分析时点的报价不再读回(monkeypatch, store):  # noqa: F811
    p = Q._peer_cache_path(store, AS_OF)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"AAA": dict(price="99", as_of="2026-12-23", source="tiingo_iex", source_id="s")}), encoding="utf-8")
    _iex(monkeypatch)
    assert Q.fetch_peer_quotes_cached(["AAA"], store, AS_OF)[0]["AAA"].price == D("10.0")


# ── 6 没取全不存；补取不混源 ──
def test_没取全的同业报价不存档_下一阶段整批重取(monkeypatch, store):  # noqa: F811
    names = [f"T{i}" for i in range(150)]
    _iex(monkeypatch, bad=lambda ts: "t0" in ts)
    _tx(monkeypatch, down=True)
    assert len(Q.fetch_peer_quotes_cached(names, store, AS_OF)[0]) == 50
    _iex(monkeypatch, bad=lambda ts: True)
    _tx(monkeypatch)
    got, _ = Q.fetch_peer_quotes_cached(names, store, AS_OF)
    assert len(got) == 150 and {q.source for q in got.values()} == {"tencent_us"}


def test_名单新增的同业与存档不同源时不混用(monkeypatch, store):  # noqa: F811
    _iex(monkeypatch)
    Q.fetch_peer_quotes_cached(["AAA"], store, AS_OF)
    _iex(monkeypatch, bad=lambda ts: True)
    _tx(monkeypatch)
    got, notes = Q.fetch_peer_quotes_cached(["AAA", "BBB"], store, AS_OF)
    assert set(got) == {"AAA"} and any("BBB" in n and "不混用" in n for n in notes)


# ── 14 真的一批成功一批失败；9 空列表 ──
def test_一批成功一批失败时全部换成腾讯(monkeypatch, store):  # noqa: F811
    _iex(monkeypatch, bad=lambda ts: "t0" in ts)
    _tx(monkeypatch)
    got, _ = Q.fetch_peer_quotes([f"T{i}" for i in range(150)], store)
    assert len(got) == 150 and {q.source for q in got.values()} == {"tencent_us"}


def test_Tiingo返回空列表也换腾讯(monkeypatch, store):  # noqa: F811
    _iex(monkeypatch, rows=[])
    _tx(monkeypatch)
    assert Q.fetch_peer_quotes(["AAA"], store)[0]["AAA"].source == "tencent_us"


# ── 12 失败的请求不计用量 ──
def test_请求失败不计入用量(monkeypatch, store):  # noqa: F811
    _iex(monkeypatch, bad=lambda ts: "t0" in ts)
    _tx(monkeypatch)
    Q.fetch_peer_quotes([f"T{i}" for i in range(150)], store)
    assert len(Q.tiingo_used(store)) == 50
    monkeypatch.setattr(U, "_http", lambda *a, **k: (_ for _ in ()).throw(Q.QuoteUnavailable("HTTP 500")))
    with pytest.raises(Q.QuoteUnavailable):
        U._tiingo_rows("ZZZ", START, AS_OF, store)
    assert "ZZZ" not in Q.tiingo_used(store)


# ── 4 日线只回几根 ──
def test_日线只回几根时试备用(monkeypatch, store):  # noqa: F811
    _chain(monkeypatch, tiingo=lambda *a: _tiingo()[-2:], fmp=_fmp)
    monkeypatch.setattr(U, "MIN_BARS", 100)
    rows, label = U.history("NVDA", START, AS_OF, store)
    assert len(rows) > 200 and "FMP" in label and "只有 2 根" in label


def test_都只有几根时取最长的并说明_不存档(monkeypatch, store):  # noqa: F811
    _chain(monkeypatch, tiingo=lambda *a: _tiingo()[-9:])
    rows, label = U.history("NEWCO", START, AS_OF, store)
    assert len(rows) == 9 and label.startswith("ℹ") and "只有 9 根" in label
    assert not list(store.root.rglob("us_daily_*"))


# ── 3 申报之后拆股 ──
def _shares(filed):
    return Fact(key="shares_outstanding", value=D(2460), unit="股", period="2026Q1", as_of=filed, source_id="s", method=Method.REPORTED)


@pytest.mark.parametrize("filed,day,want", [
    (date(2026, 5, 29), date(2026, 6, 19), 24600),       # 申报后、报价前拆股
    (date(2026, 5, 29), date(2026, 6, 9), None),         # 报价时还没拆
    (date(2026, 8, 28), AS_OF, None)])                   # 申报的已是拆股后的股数
def test_申报日到报价日之间拆过股时股数同步调整(monkeypatch, store, filed, day, want):  # noqa: F811
    _chain(monkeypatch, tiingo=lambda *a: _tiingo())
    f, why = U.split_adjusted(_shares(filed), "NVDA", day, store)
    if want is None:
        assert f is None and why == ""
    else:
        assert f.value == want and f.as_of == date(2026, 6, 10) and "10" in why
        assert Q.latest_shares([_shares(filed), f], day)[0] is f


def test_拆股记录取不到时说明没核对(monkeypatch, store):  # noqa: F811
    _chain(monkeypatch)
    f, why = U.split_adjusted(_shares(date(2026, 5, 29)), "NVDA", AS_OF, store)
    assert f is None and "没能核对" in why


def test_美股流水线用调整后的股数(monkeypatch):
    import inspect
    from ir_agent import pipeline
    assert "split_adjusted(" in inspect.getsource(pipeline._run_us)


# ── 10 来源写实际用的 ──
def test_估值说明不再写死Tiingo():
    from pathlib import Path
    for f in ("relval_sheet.py", "relval_data_us.py"):
        assert "Tiingo IEX" not in Path("ir_agent", f).read_text(encoding="utf-8")


def test_同一天先跑过别的公司_不同源的存档不让这家的同业全部落选(monkeypatch, store):  # noqa: F811
    # 2026-12-23 实测：可口可乐先跑、存的是 Tiingo；PLTR 后跑、整批改用腾讯，274 家同业全被「不混用」扔掉
    _iex(monkeypatch)
    Q.fetch_peer_quotes_cached(["KO1", "KO2", "BOTH"], store, AS_OF)
    _iex(monkeypatch, bad=lambda ts: True)
    _tx(monkeypatch)
    want = ["BOTH", "AAA", "BBB", "CCC"]
    got, notes = Q.fetch_peer_quotes_cached(want, store, AS_OF)
    assert set(got) == {"AAA", "BBB", "CCC"} and any("BOTH" in n and "不混用" in n for n in notes)
    again, _ = Q.fetch_peer_quotes_cached(want, store, AS_OF)          # 后面各步同一份
    assert {t: (q.price, q.source) for t, q in again.items()} == {t: (q.price, q.source) for t, q in got.items()}
    assert set(Q.fetch_peer_quotes_cached(["KO1", "KO2"], store, AS_OF)[0]) == {"KO1", "KO2"}
