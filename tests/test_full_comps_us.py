"""美股可比：按 IEX 市值就近选六家，可比表与 A 股同一套指标；PE 分母用按日期对齐的同业 TTM。不联网。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from ir_agent import full
from ir_agent.comparables import Sized, nearest, select
from ir_agent.ledger import Fact, FactLedger, Method
from ir_agent.periods_spot import spot_period
from ir_agent.relval_data import flow_ttm
from ir_agent.sources.industry import Member, Peers
from ir_agent.sources.us_industry import UsClassification
from ir_agent.sources.us_peers import PeerBook
from ir_agent.sources.us_quotes import Quote

AS_OF = date(2026, 10, 26)
QDAY = date(2026, 10, 23)
SPOT = spot_period(QDAY)
AAPL_ENDS = {"2024FY": date(2024, 9, 28), "2025FY": date(2025, 9, 27), "2025Q1-Q3": date(2025, 6, 28),
             "2026Q1-Q3": date(2026, 6, 27)}


def _f(key, period, v, as_of, unit="美元"):
    return Fact(key=key, value=D(str(v)), unit=unit, currency="USD" if unit == "美元" else None,
                period=period, as_of=as_of, source_id="cf", method=Method.REPORTED)


def _book(t, shares, np_fy=10, quarterly=None):
    """九月财年（与苹果同历）的同业；quarterly={标签: 归母净利润累计} 给出季报。"""
    ends = dict(AAPL_ENDS)
    fs = [_f("shares_outstanding", "2026-10-01", shares, date(2026, 8, 1), unit="股")]
    for p in ("2024FY", "2025FY"):
        filed = ends[p] + timedelta(days=40)
        fs += [_f("revenue", p, 100, filed), _f("net_profit_attr_parent", p, np_fy, filed),
               _f("equity_attr_parent", p, 50, filed), _f("total_assets", p, 120, filed)]
    for p, v in (quarterly or {}).items():
        fs.append(_f("net_profit_attr_parent", p, v, ends[p] + timedelta(days=40)))
    return PeerBook(ticker=t, name=t.title(), cik="1", fye="0927", facts=fs, ends=ends)


CAPS = {"P1": 900, "P2": 700, "P3": 500, "P4": 300, "P5": 200, "P6": 150, "P7": 90, "P8": 40}


@pytest.fixture
def r(tmp_path):
    from ir_agent.us_align import calendarize
    books = {t: _book(t, shares=c, quarterly={"2025Q1-Q3": 7, "2026Q1-Q3": 9}) for t, c in CAPS.items()}
    books["NOCAP"] = _book("NOCAP", shares=1)
    books["NOCAP"].facts = [f for f in books["NOCAP"].facts if f.key != "shares_outstanding"]
    q = Quote(price=D(1), as_of=QDAY, source="tiingo_iex", source_id="iex")
    led = FactLedger()
    for f in _book("AAPL", 400, quarterly={"2025Q1-Q3": 70, "2026Q1-Q3": 90}).facts:
        if f.key != "shares_outstanding":
            led.put(f)
    led.put(_f("market_cap", SPOT, 400, QDAY))
    led.put(_f("last_price", SPOT, 1, QDAY))
    led.put(_f("net_profit_ttm", "2026Q1-Q3", 30, date(2026, 8, 6)))
    peers = Peers(target="AAPL", target_name="Apple Inc.",
                  classification=UsClassification(code="AAPL", name="Apple Inc.", path="3571",
                                                  used_path="FF49-35 Hardw 计算机", level=1),
                  members=[Member(t, t.title()) for t in books])
    return SimpleNamespace(
        ledger=led, period="2025FY", as_of=AS_OF, peer_set=peers, peer_books=books,
        peer_statements={t: calendarize(b, AAPL_ENDS, AS_OF) for t, b in books.items()},
        peer_quotes={t: q for t in books}, peer_notes=[], target_ends=AAPL_ENDS,
        quotes=SimpleNamespace(facts=[_f("market_cap", SPOT, 400, QDAY)]))


def test_nearest与原select同序(monkeypatch):
    sized = [Sized(c, c, D(v)) for c, v in {"T": 300, **CAPS}.items()]
    chosen, me = nearest(sized, "T", 6)
    from ir_agent import comparables
    monkeypatch.setattr(comparables, "fetch_caps", lambda codes, session=None: (sized, []))
    peers = SimpleNamespace(target="T", codes=list(CAPS), members=list(CAPS))
    assert [s.code for s in select(peers, 6).chosen] == [s.code for s in chosen]
    assert me.code == "T" and len(chosen) == 6


def test_美股可比按IEX市值就近六家且无市值者不进(r):
    human, prompt, err = full._load_comps("AAPL", r, AS_OF, None)
    assert err == ""
    assert r.comps_codes == ["P1", "P2", "P3", "P4", "P5", "P6"]          # 400 居中，两侧就近
    assert "NOCAP" not in r.comps_codes
    assert "可比公司 6 家" in human and "亿美元" in human and "NOCAP" in human   # 剔除原因留在摘要里


def test_美股可比表PE用对齐后的TTM(r):
    full._load_comps("AAPL", r, AS_OF, None)
    # 同业 TTM = 2026Q1-Q3 累计 9 + 2025FY 10 − 2025Q1-Q3 7 = 12；市值 = 股数 × 1
    row_led = full._us_comps_ledger(r, "P3", SPOT)
    assert row_led.get("net_profit_ttm", "2026Q1-Q3", as_of=AS_OF).value == D(12)
    assert row_led.get("market_cap", SPOT, as_of=AS_OF).value == D(500)


def test_行情日与本司相差超过三天的同业不进可比(r):
    r.peer_quotes["P3"] = Quote(price=D(1), as_of=QDAY - timedelta(days=4), source="tiingo_iex", source_id="iex")
    human, _p, _e = full._load_comps("AAPL", r, AS_OF, None)
    assert "P3" not in r.comps_codes
    assert "P3" in human and "2026-10-19" in human and "相差 4 天" in human


# ── 报价日 3 天容差（用户 2026-12-02）──────────────────────────────

def test_报价日相差三天以内的同业保留(r):
    r.peer_quotes["P3"] = Quote(price=D(1), as_of=QDAY - timedelta(days=3), source="tiingo_iex", source_id="iex")
    human, _p, _e = full._load_comps("AAPL", r, AS_OF, None)
    assert "P3" in r.comps_codes
    assert "相差 3 天" in human and "3 天内视为同一时点" in human


def test_报价日相同不写相差说明(r):
    human, _p, _e = full._load_comps("AAPL", r, AS_OF, None)
    assert "视为同一时点" not in human


@pytest.mark.parametrize("gap,whole", [(2, False), (4, True)])
def test_同业全部晚于本司超过三天才整节说明(gap, whole):
    q = date(2026, 11, 25)
    note = full._peer_date_gap_note(q, {"A": q + timedelta(days=gap), "B": q + timedelta(days=gap)})
    assert bool(note) is whole
    if whole:
        assert "2026-11-25" in note and "4 天" in note and "3 天" in note


def test_同业全部早于本司两天不整节说明():          # NVDA-1127 型：同业 11-25、本司 11-27
    q = date(2026, 11, 27)
    assert full._peer_date_gap_note(q, {"A": date(2026, 11, 25)}) == ""


def test_可比全部被剔除时按原因计数_不说市值全部取不到(r):
    for t in list(r.peer_quotes):
        r.peer_quotes[t] = Quote(price=D(1), as_of=QDAY - timedelta(days=10), source="tiingo_iex", source_id="iex")
    _h, _p, err = full._load_comps("AAPL", r, AS_OF, None)
    assert "市值全部取不到" not in err
    assert "报价日相差超过 3 天" in err


def test_没有同业数据时说明原因_不碰A股():
    r = SimpleNamespace(ledger=FactLedger(), period="2025FY", quotes=None)
    human, prompt, err = full._load_comps("AAPL", r, AS_OF, None)
    assert (human, prompt) == ("", "") and "行业同业未取到" in err


def test_美股账本季报截止的流量TTM():
    led = FactLedger()
    for p, v, d in (("2026Q1-Q3", 9, date(2026, 8, 6)), ("2025FY", 10, date(2025, 11, 6)),
                    ("2025Q1-Q3", 7, date(2025, 8, 6))):
        led.put(_f("operating_profit", p, v, d))
    assert flow_ttm(led, "operating_profit", (2026, 3), AS_OF) == D(12)


def test_A股流量TTM仍只认中报年报():
    led = FactLedger()
    for p in ("2026Q1-Q3", "2025FY", "2025Q1-Q3"):
        led.put(Fact(key="operating_profit", value=D(1), unit="元", currency="CNY", period=p,
                     as_of=date(2026, 10, 1), source_id="em", method=Method.REPORTED))
    assert flow_ttm(led, "operating_profit", (2026, 3), AS_OF) is None


def test_同业PE与PB由倍数算子算出_不只本司一家(r):
    full._load_comps("AAPL", r, AS_OF, None)
    row_led = full._us_comps_ledger(r, "P3", SPOT)
    assert row_led.get("pe_ttm", SPOT, as_of=AS_OF).value == D(500) / D(12)
    assert row_led.get("pb", SPOT, as_of=AS_OF).value == D(500) / D(50)


def test_可比池先取同一SIC及其上位码_够四家就不扩到全FF49(r):
    for t, sic in (("P1", "3576"), ("P2", "3577"), ("P3", "3571"), ("P4", "3570"),
                   ("P5", "3571"), ("P6", "3572"), ("P7", "3571"), ("P8", "3571")):
        r.peer_books[t].sic = sic
    r.peer_set.classification = type(r.peer_set.classification)(
        code="AAPL", name="Apple Inc.", path="3571", used_path="FF49-35 Hardw 计算机", level=1)
    human, _p, err = full._load_comps("AAPL", r, AS_OF, None)
    assert err == "" and set(r.comps_codes) == {"P3", "P4", "P5", "P7", "P8"}
    assert "SIC 3571" in human


def test_同一SIC不足四家时退到三位码再退到全行业(r):
    for t, sic in (("P1", "3576"), ("P2", "3576"), ("P3", "3571"), ("P6", "3576"), ("P7", "3576"),
                   ("P4", "3672"), ("P5", "3672"), ("P8", "3672"), ("NOCAP", "3571")):
        r.peer_books[t].sic = sic
    r.peer_set.classification = type(r.peer_set.classification)(
        code="AAPL", name="Apple Inc.", path="3571", used_path="FF49-35 Hardw 计算机", level=1)
    human, _p, _e = full._load_comps("AAPL", r, AS_OF, None)
    # 同码 + 上位码只有 P3 一家有市值 → 退到 357x：P4 / P5 市值更近但不在 357x，不选
    assert set(r.comps_codes) == {"P1", "P2", "P3", "P6", "P7"} and "357" in human

def test_按主营业务归类_先用同SIC占名额_上下游不进(r, tmp_path, monkeypatch):
    from ir_agent.sources import tenk
    for t, b in r.peer_books.items():
        b.sids = {"submissions": t}
    r.sec_meta = {"submissions_sid": "AAPL"}
    r.store = SimpleNamespace(root=tmp_path, load=lambda sid: SimpleNamespace(payload=sid))
    r.annual_url = "10-K"
    monkeypatch.setattr(tenk, "business_opening", lambda sub, store, as_of: f"{sub} makes smartphones" if sub != "P4" else "")
    asked = []

    def ask(p):
        asked.append(p)
        return "\n".join(f"归类: P{i} | {'上下游' if i == 3 else '同业务'} | 「smartphones」 | 手机" for i in range(1, 9) if i != 4)
    r.peer_file = tmp_path / "out" / "可比归类.json"
    r.ask_peers = ask
    human, prompt, err = full._load_comps("AAPL", r, AS_OF, None)
    assert "P3" not in r.comps_codes and "P4" not in r.comps_codes and len(r.comps_codes) == 6 and not err
    assert "P4 P4：" not in asked[0] and "同业务：手机" in human and "可比公司选取规则已更新" in human and "同业务" in prompt
    codes, r.ask_peers = r.comps_codes, None
    full._load_comps("AAPL", r, AS_OF, None)
    assert r.comps_codes == codes and len(asked) == 1


def test_业务介绍开头_取年报正文不取小标题(monkeypatch):
    from pathlib import Path

    from ir_agent.sources import edgar, tenk
    html = (Path(__file__).parent / "fixtures/edgar/aapl_10k_excerpt.htm").read_text(encoding="utf-8", errors="ignore")
    monkeypatch.setattr(tenk, "latest_10k", lambda *a: SimpleNamespace(url="u"))
    monkeypatch.setattr(edgar, "get_text", lambda *a, **k: (html, "sid"))
    got = tenk.business_opening({"cik": "1"}, None, AS_OF)
    assert "smartphones" in got and len(got) <= 900


def test_同SIC再多也给同大行业其他码留名额(monkeypatch):
    # 高通是 SIC 3663，英伟达 3674 有二十多家同码公司，高通此前连候选都进不了（2026-12-24 真数据）
    from decimal import Decimal

    from ir_agent.comparables import Sized
    from ir_agent.sources import tenk
    monkeypatch.setattr(tenk, "business_opening", lambda sub, store, as_of: "chips")
    pool = [Sized("ME", "Me", Decimal(1000)), *(Sized(f"S{i}", "s", Decimal(900 - i)) for i in range(30))]
    other = [Sized(f"X{i}", "x", Decimal(990 - i * 200)) for i in range(5)] + [Sized("X9", "x", Decimal(1))]
    books = {s.code: SimpleNamespace(sids={"submissions": "s"}) for s in [*pool, *other]}
    r = SimpleNamespace(peer_books=books, store=SimpleNamespace(load=lambda sid: SimpleNamespace(payload=sid)), sec_meta={},
                        peer_set=SimpleNamespace(target_name="Me"))
    _, got = full._us_candidates("ME", r, AS_OF, pool, [s for s in [*pool, *other] if s.code != "ME"])
    codes = [c.sized.code for c in got]
    assert codes[:20] == [f"S{i}" for i in range(20)] and set(codes[20:]) == {f"X{i}" for i in range(5)}
