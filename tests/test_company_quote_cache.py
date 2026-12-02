"""美股本司行情按分析时点存档、各阶段回放（用户 2026-12-02 选方案 1）。不联网。

NVDA-1127：本司价格每个阶段重新取（149.30、147.33、150.49），同业只在阶段① 缓存一次，跨过一个美股交易日
两边报价日就对不上。本司与同业在同一次运行里取、按分析时点存档，之后各阶段回放同一份。"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal as D

import pytest

from ir_agent.sources import us_quotes
from ir_agent.sources.snapshot import SnapshotStore

AS_OF = date(2026, 11, 27)


def _q(px, day, src="fmp"):
    return us_quotes.Quote(price=D(px), as_of=day, source=src, source_id=f"{src}_sid",
                           market_cap=D("3598100") if src == "fmp" else None)


def _fake(monkeypatch, quotes: dict, fail=()):
    """quotes = {来源名: Quote}；fail 里的来源抛 QuoteUnavailable。返回调用记录。"""
    calls = []

    def sources(ticker, as_of, today=None):
        def mk(name):
            def f(t, store):
                calls.append(name)
                if name in fail:
                    raise us_quotes.QuoteUnavailable(f"{name} 不可用")
                return quotes[name]
            return f
        return [(n, mk(n)) for n in quotes]
    monkeypatch.setattr(us_quotes, "quote_sources", sources)
    return calls


def _run(store, today):
    srcs = us_quotes.quote_sources_cached("NVDA", AS_OF, store, today=today)
    return [n for n, _ in srcs], [f("NVDA", store) for _n, f in srcs]


def test_第一次取价落存档_之后各阶段回放同一个价(monkeypatch, tmp_path):
    store = SnapshotStore(tmp_path)
    _fake(monkeypatch, {"fmp_quote": _q("149.30", date(2026, 11, 25)),
                        "tiingo": _q("149.30", date(2026, 11, 25), "tiingo")})
    names1, got1 = _run(store, date(2026, 11, 27))
    calls = _fake(monkeypatch, {"tiingo": _q("147.33", date(2026, 11, 27), "tiingo")})   # 阶段③：行情已变
    names2, got2 = _run(store, date(2026, 11, 28))
    assert names2 == names1 == ["fmp_quote", "tiingo"]      # 按阶段① 的来源顺序回放，不随「今天」改
    assert [q.price for q in got2] == [q.price for q in got1] == [D("149.30")] * 2
    assert got2[0].market_cap == D("3598100") and got2[0].source_id == "fmp_sid"
    assert calls == []                                       # 回放不联网


def test_阶段一某来源失败时不存它_回放只有成功的来源(monkeypatch, tmp_path):
    store = SnapshotStore(tmp_path)
    _fake(monkeypatch, {"fmp_quote": _q("1", AS_OF), "tiingo": _q("149.30", date(2026, 11, 25), "tiingo")},
          fail=("fmp_quote",))
    srcs = us_quotes.quote_sources_cached("NVDA", AS_OF, store, today=AS_OF)
    with pytest.raises(us_quotes.QuoteUnavailable):
        srcs[0][1]("NVDA", store)
    srcs[1][1]("NVDA", store)
    names, got = _run(store, date(2026, 11, 28))
    assert names == ["tiingo"] and got[0].price == D("149.30")


def test_不同分析时点与不同代码各存各的(monkeypatch, tmp_path):
    store = SnapshotStore(tmp_path)
    _fake(monkeypatch, {"tiingo": _q("10", date(2026, 11, 25), "tiingo")})
    _run(store, AS_OF)
    calls = _fake(monkeypatch, {"tiingo": _q("20", date(2026, 11, 26), "tiingo")})
    us_quotes.quote_sources_cached("NVDA", date(2026, 11, 28), store)[0][1]("NVDA", store)
    us_quotes.quote_sources_cached("AAPL", AS_OF, store)[0][1]("AAPL", store)
    assert calls == ["tiingo", "tiingo"]


def test_存档损坏时当作没有存档重新取并覆盖(monkeypatch, tmp_path):
    store = SnapshotStore(tmp_path)
    p = us_quotes._company_cache_path(store, "NVDA", AS_OF)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("not json", encoding="utf-8")
    calls = _fake(monkeypatch, {"tiingo": _q("149.30", date(2026, 11, 25), "tiingo")})
    _names, got = _run(store, AS_OF)
    assert calls == ["tiingo"] and got[0].price == D("149.30")
    assert json.loads(p.read_text(encoding="utf-8"))["tiingo"]["price"] == "149.30"


def test_存档里的报价日晚于分析时点时不用(monkeypatch, tmp_path):
    store = SnapshotStore(tmp_path)
    p = us_quotes._company_cache_path(store, "NVDA", AS_OF)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"tiingo": {"price": "1", "as_of": "2026-11-28", "source": "tiingo",
                                        "source_id": "x", "market_cap": None}}), encoding="utf-8")
    calls = _fake(monkeypatch, {"tiingo": _q("149.30", date(2026, 11, 25), "tiingo")})
    _names, got = _run(store, AS_OF)
    assert calls == ["tiingo"] and got[0].price == D("149.30")


def test_读回存档时给出说明(monkeypatch, tmp_path):
    store = SnapshotStore(tmp_path)
    _fake(monkeypatch, {"tiingo": _q("149.30", date(2026, 11, 25), "tiingo")})
    _run(store, AS_OF)
    assert us_quotes.company_quote_cache_note("NVDA", AS_OF, store) == \
        "本司行情读回分析时点 2026-11-27 首次取数时的存档（报价日 2026-11-25，各阶段用同一价格）"
    assert us_quotes.company_quote_cache_note("AAPL", AS_OF, store) == ""
