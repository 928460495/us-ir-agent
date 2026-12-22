#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""折现率的市场输入：无风险利率、信用利差（spec 2026-12-22-discount-rate-inputs）。

每个输入交出一条记录 `{name, value, date, source, status, why}`，status 为：
  live      主源取到　　backup    备用来源取到（真实市场数据，只是换了来源）
  constant  全部失败、用了写死的常量 —— **估值不能直接采用**，由上层标 ⚠
  degraded  退回较粗的口径（如地区溢价取不到，按纯美国 ERP）
  clamped    取到了，但按方法的上下限截过（A 股 ERP）

此前抓 FRED 网页版 CSV（fredgraph.csv）被对方拒绝后静默改用 4.25%，只在工作簿备注里写了一句（NVDA-1221）。
现在走 FRED 官方接口（FRED_API_KEY），备用为美国财政部（官方，免 key）与 FMP；都只取分析时点看得到的数。
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re
import urllib.parse

import us_data as D

FRED_API = "https://api.stlouisfed.org/fred/series/observations"
TREASURY = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/"
            "{y}/all?type=daily_treasury_yield_curve&field_tdr_date_value={y}&_format=csv")
FMP = "https://financialmodelingprep.com/stable/treasury-rates"
RATINGS = "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/ratings.html"
_UA = {"User-Agent": "python-urllib"}
MAX_AGE = 14                    # 日度序列超过这么多天没有新值，当作没取到

RF_NAME, SPREAD_NAME = "无风险利率", "信用利差"
RF_CONST = 0.0425
# ICE BofA 期权调整利差（OAS）
SPREAD_SERIES = {"AAA": "BAMLC0A1CAAA", "AA": "BAMLC0A2CAA", "A": "BAMLC0A3CA",
                 "BBB": "BAMLC0A4CBBB", "BB": "BAMLH0A1HYBB", "B": "BAMLH0A2HYB",
                 "CCC及以下": "BAMLH0A3HYC"}
SPREAD_CONST = {"AAA": .0045, "AA": .0060, "A": .0070, "BBB": .0100,
                "BB": .0155, "B": .0275, "CCC及以下": .1050}
_DAMODARAN_ROW = {"AAA": "Aaa/AAA", "AA": "Aa2/AA", "A": "A2/A", "BBB": "Baa2/BBB", "BB": "Ba2/BB", "B": "B2/B",
                  "CCC及以下": "Caa/CCC"}


class _Miss(LookupError):
    """这个来源没给出能用的数（文字进 `why`，不得带网址查询串或 key）。"""


def item(name: str, value: float, date: str, source: str, status: str, why: str = "") -> dict:
    return dict(name=name, value=round(float(value), 8), date=date, source=source, status=status, why=why)


def _latest(rows, last: dt.date) -> tuple[float, str]:
    """[(日期, 百分数)] → 不晚于 `last` 的最新一条（小数, ISO 日期）；没有或过旧则 `_Miss`。"""
    ok = [(d, v) for d, v in rows if v is not None and d <= last]
    if not ok:
        raise _Miss("分析时点前没有数据")
    d, v = max(ok)
    if (last - d).days > MAX_AGE:
        raise _Miss(f"最新一条是 {d}，太旧")
    return v / 100, d.isoformat()


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _key(name: str) -> str:
    k = os.environ.get(name, "").strip()
    if not k:
        raise _Miss(f"未设置 {name}")
    return k


def fred_latest(series_id: str, as_of: dt.date) -> tuple[float, str]:
    """FRED 官方接口：分析时点当天看得到的最新一条。时点是今天或昨天时不带版本参数 —— FRED 按美国时间计日期，
    本机日期跑在前面时会拒绝。"""
    q = {"series_id": series_id, "file_type": "json", "sort_order": "desc", "limit": 15,
         "observation_end": as_of.isoformat(), "api_key": _key("FRED_API_KEY")}
    if as_of < dt.date.today() - dt.timedelta(days=1):
        q["realtime_start"] = q["realtime_end"] = as_of.isoformat()
    obs = json.loads(D._get(f"{FRED_API}?{urllib.parse.urlencode(q)}", _UA, timeout=20)).get("observations") or []
    return _latest([(dt.date.fromisoformat(o["date"]), _num(o.get("value"))) for o in obs], as_of)


def _treasury(as_of: dt.date) -> tuple[float, str]:
    last, rows = as_of - dt.timedelta(days=1), []
    err = None
    for y in dict.fromkeys((last.year, (last - dt.timedelta(days=MAX_AGE)).year)):
        try:                             # 一月初当年文件可能是空的或 404：一年取不到不能丢掉另一年
            for r in csv.DictReader(io.StringIO(D._get(TREASURY.format(y=y), _UA, timeout=20).decode())):
                rows.append((dt.datetime.strptime(r["Date"], "%m/%d/%Y").date(), _num(r.get("10 Yr"))))
        except Exception as e:                              # noqa: BLE001
            err = e
    if not rows and err is not None:
        raise err
    return _latest(rows, last)


def _fmp(as_of: dt.date) -> tuple[float, str]:
    last = as_of - dt.timedelta(days=1)
    q = {"from": (last - dt.timedelta(days=MAX_AGE)).isoformat(), "to": last.isoformat(), "apikey": _key("FMP_API_KEY")}
    rows = json.loads(D._get(f"{FMP}?{urllib.parse.urlencode(q)}", _UA, timeout=20))
    return _latest([(dt.date.fromisoformat(str(r["date"])[:10]), _num(r.get("year10"))) for r in rows], last)


_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")


def _ratings_text(raw: bytes) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>|&nbsp;", " ", raw.decode("utf-8", "replace")))


def _damodaran_spread(rating: str, as_of: dt.date) -> tuple[float, str]:
    def load() -> bytes:
        raw = D._get(RATINGS, _UA)
        if _DAMODARAN_ROW["AAA"] not in _ratings_text(raw):      # 先验内容再落缓存：错误页不能占住 30 天
            raise _Miss("返回的不是评级表")
        return raw
    text = _ratings_text(D._cached_bytes("damodaran_ratings.html", load, ttl_hours=24 * 30))
    when = re.search(r"as of\s+(" + "|".join(_MONTHS) + r")\s+(\d{4})", text)
    if not when:
        raise _Miss("看不出是哪个月的表")
    ym = (int(when.group(2)), _MONTHS.index(when.group(1)) + 1)
    if ym > (as_of.year, as_of.month):
        raise _Miss(f"表是 {ym[0]}-{ym[1]:02d} 版，晚于分析时点")
    m = re.search(re.escape(_DAMODARAN_ROW[rating]) + r"\s+(\d+(?:\.\d+)?)\s*%", text)
    if not m:
        raise _Miss("表里找不到该评级")
    return float(m.group(1)) / 100, f"{ym[0]}-{ym[1]:02d}"


def _first(name: str, chain: list, const: float, const_src: str) -> dict:
    """依次尝试 [(来源名, 状态, 取数函数)]；全失败用常量，`why` 写明各来源为什么没取到。"""
    why = []
    for src, status, fn in chain:
        try:
            v, d = fn()
            return item(name, v, d, src, status, "；".join(why))
        except Exception as e:                              # noqa: BLE001
            # 自己和上游（LookupError）写的原因照录；其余异常的文字可能带网址，只留类型
            why.append(f"{src}：{e}" if type(e) in (_Miss, LookupError) else f"{src}：取数出错（{type(e).__name__}）")
    return item(name, const, "", const_src, "constant", "；".join(why))


def riskfree(as_of: dt.date | None = None, given: dict | None = None) -> dict:
    """十年期美债。`given`（上游从账本给的 {value, date, source}）优先 —— 与研报正文是同一个数。"""
    if given:
        return item(RF_NAME, given["value"], given["date"], given["source"], "live")
    t = as_of or dt.date.today()
    return _first(RF_NAME, [("FRED DGS10", "live", lambda: fred_latest("DGS10", t)),
                            ("美国财政部收益率曲线", "backup", lambda: _treasury(t)),
                            ("FMP treasury-rates", "backup", lambda: _fmp(t))], RF_CONST, "写死的常量")


def spread(rating: str, as_of: dt.date | None = None, lookup=None) -> dict:
    """该评级的信用利差。`lookup(序列号) -> (小数, 日期) | None`：上游用自己的 FRED 客户端取（带快照），
    取不到可抛 LookupError 说明原因。"""
    t, sid = as_of or dt.date.today(), SPREAD_SERIES[rating]

    def fred():
        if lookup is None:
            return fred_latest(sid, t)
        hit = lookup(sid)
        if hit is None:
            raise _Miss("没取到")
        return hit
    return _first(SPREAD_NAME, [(f"ICE BofA {rating} OAS（FRED {sid}）", "live", fred),
                                (f"Damodaran 评级利差表 {rating}", "backup", lambda: _damodaran_spread(rating, t))],
                  SPREAD_CONST[rating], "写死的常量表")


def label(x: dict) -> str:
    """工作簿备注：来源与日期；用了常量时写明原因。"""
    if x["status"] == "constant":
        return f"⚠ 用了常量，不是市场值，请核对（{x['why']}）"
    return x["source"] + (f"，{x['date']}" if x["date"] else "") + (f"（备用来源；{x['why']}）" if x["status"] == "backup" else "")
