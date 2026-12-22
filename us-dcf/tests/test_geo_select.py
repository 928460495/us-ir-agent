"""地区收入 → 加权国别风险溢价（spec 2026-12-22-batch1）。十家公司的真实成员金额；此前四处算错各一条回归。不联网。"""
import json
import time
from pathlib import Path

import pytest

import us_data as D
import us_geo as G

FX = Path(__file__).parent / "fixtures"
CO = json.loads((FX / "geo_members.json").read_text(encoding="utf-8"))
CRP = json.loads((FX / "crp_2026.json").read_text(encoding="utf-8"))
BASE = 0.0397 - CRP["us_crp"]


def sec(t):
    c = CO[t]
    return G.pick({"geo": c["geo"], "segment": c["segment"]}, c["totals"], CRP)


def erp(r):
    return BASE + sum(x["weight"] * x["crp"] for x in r["rows"])


def w(r):
    return {x["mapped"]: round(x["weight"], 3) for x in r["rows"]}


@pytest.mark.parametrize("t,want", [("NVDA", 4.17), ("AAPL", 4.42), ("CAT", 4.72), ("ORCL", 4.50), ("COST", 4.16),
                                    ("JNJ", 4.53), ("TSLA", 4.55), ("ADBE", 4.61), ("KO", 4.91)])
def test_SEC地区表选出的加权ERP(t, want):
    r = sec(t)
    assert r["cover"] == pytest.approx(1, abs=0.005) and sum(x["weight"] for x in r["rows"]) == pytest.approx(1)
    assert erp(r) * 100 == pytest.approx(want, abs=0.02)


def test_XOM的SEC没有地区表_用FMP过同一套规则():
    assert sec("XOM") is None
    r = G.pick({"geo": CO["XOM"]["fmp"]}, CO["XOM"]["totals"], CRP, min_cover=0.95)
    assert erp(r) * 100 == pytest.approx(4.87, abs=0.02)


# ── 此前算错的四处 ──
def test_美国约等于其余之和_不被当成合计删掉():
    assert w(sec("TSLA"))["UNITED STATES"] == 0.502


@pytest.mark.parametrize("name,kind", [("Non-US", "nonus"), ("NonUs", "nonus"), ("Australia", "country"), ("AU", "country"),
                                       ("Russia", "country"), ("Belarus", "country"), ("Austria", "country")])
def test_名称里带US不等于美国(name, kind):
    a = G.classify(name, CRP)
    assert a.kind == kind and a.country != "UNITED STATES"


def test_西半球除美国不算美国():
    a = G.classify("WesternHemisphereExcludingUs", CRP)
    assert a.kind == "region" and a.ex_us


def test_FMP覆盖率不足被拒():
    assert G.pick({"geo": CO["KO"]["fmp"]}, CO["KO"]["totals"], CRP, min_cover=0.95) is None




def test_GDP只读到区域小计之前(monkeypatch):
    """同一张表尾部还有 China / Japan / India 小计行，第 2 列是 ERP 不是 GDP，会把三国 GDP 覆盖成接近 0。"""
    rows = [("Country", "GDP"), ("China", 18_000_000), ("Laos", 15_000), ("Region", "Weighted Average: ERP"),
            ("Asia", 0.057), ("For updating industry average spreadsheets", None), ("China", 0.0514)]
    assert D._country_gdp(rows) == {"CHINA": 18_000_000.0, "LAOS": 15_000.0}


# ── 其他规则 ──
def test_区域里单列国家的拆开():
    m = w(sec("CAT"))
    assert m["UNITED STATES"] == 0.486 and m["CANADA"] == 0.055


def test_地区轴太笼统时改看经营分部():
    r = sec("AAPL")
    assert {x["segment"] for x in r["rows"]} >= {"GreaterChinaSegment", "JapanSegment"} or "CHINA" in w(r)


def test_只披露美国_其余按非美并说明():
    r = G.pick({"geo": {"US": 60.0}}, [100.0], CRP)
    assert [round(x["weight"], 2) for x in r["rows"]] == [0.6, 0.4] and any("只单列了美国" in n for n in r["notes"])


def test_不认识的名称按非美并列出_过多就不用():
    r = G.pick({"geo": {"US": 80.0, "Atlantis": 20.0}}, [100.0], CRP)
    assert r["rows"][1]["crp"] == CRP["exus_crp"] and any("Atlantis" in n for n in r["notes"])
    assert G.pick({"geo": {"US": 60.0, "Atlantis": 40.0}}, [100.0], CRP) is None


def test_表里没有的国家按非美并说明():
    r = G.pick({"geo": {"US": 90.0, "RU": 10.0}}, [100.0], CRP)
    assert r["rows"][1]["crp"] == CRP["exus_crp"] and "RUSSIA" in r["warn"]


@pytest.mark.parametrize("tables,totals", [({}, [100.0]), ({"geo": {}}, [100.0]), ({"geo": {"US": 50.0, "CN": 20.0}}, []),
                                           ({"geo": {"EMEA": 30.0, "APAC": 20.0}}, [100.0]), ({"geo": {"US": 0.0}}, [100.0]),
                                           ({"segment": {"DataCenter": 60.0, "Gaming": 40.0}}, [100.0])])
def test_凑不出总营收就不给(tables, totals):
    assert G.pick(tables, totals, CRP) is None


def test_负数与很多成员不崩不慢():
    many = {f"Zone{i}": 1.0 + i / 100 for i in range(40)}
    t = time.time()
    G.pick({"geo": {**many, "US": 50.0, "Elimination": -5.0}}, [100.0], CRP)
    assert time.time() - t < 3


@pytest.mark.parametrize("name,country", [("TAIWAN, PROVINCE OF CHINA", "TAIWAN"), ("KOREA, REPUBLIC OF", "KOREA"),
                                          ("CHINA", "CHINA"), ("HK", "HONG KONG"), ("UNITED STATES", "UNITED STATES"),
                                          ("ChinaIncludingHongKong", "CHINA")])
def test_国家名归类(name, country):
    assert G.classify(name, CRP).country == country


# ── 代码审查 2026-12-22 ──
def test_州代码不是国家():
    r = G.pick({"geo": {"stpr:ID": 95.0, "stpr:OR": 5.0}}, [100.0], CRP)
    assert {x["mapped"] for x in r["rows"]} == {"UNITED STATES"}


@pytest.mark.parametrize("name", ["NorthAmericaExcludingUS", "OtherNorthAmerica"])
def test_北美除美国按加拿大_不按中南美(name):
    r = G.pick({"geo": {"US": 60.0, name: 20.0, "EMEA": 20.0}}, [100.0], CRP)
    assert next(x for x in r["rows"] if x["segment"] == name)["crp"] == CRP["by_country"]["CANADA"]


@pytest.mark.parametrize("name,kind,to", [
    ("UK", "country", "UNITED KINGDOM"), ("UnitedKingdomAndIreland", "country", "UNITED KINGDOM"),
    ("LatinAmericaAndCaribbean", "region", G.LA), ("CentralAndEasternEurope", "region", G.EE),
    ("MiddleEastAndNorthAfrica", "region", G.ME), ("SouthEastAsia", "region", G.AS)])
def test_常见写法认得(name, kind, to):
    a = G.classify(name, CRP)
    assert a.kind == kind and G._rate(a, CRP)[1] == to


def test_拆分时重叠的国家只扣一次():
    r = G.pick({"geo": {"US": 20.0, "AsiaPacific": 80.0, "CN": 20.0, "HK": 5.0, "GreaterChina": 25.0}}, [100.0], CRP)
    china = sum(x["weight"] for x in r["rows"] if x["mapped"] in ("CHINA", "HONG KONG"))
    assert china == pytest.approx(0.25)


def test_不认识的名称太多时说清原因():
    why = []
    assert G.pick({"geo": {"US": 60.0, "Zorgland": 40.0}}, [100.0], CRP, why=why) is None
    assert why == ["40% 的收入所在地区名称不认识（Zorgland）"]
