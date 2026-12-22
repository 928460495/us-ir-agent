#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""地区收入 → 加权国别风险溢价（CRP）。纯函数，不联网（spec 2026-12-22-batch1-valuation-accuracy）。

公司常同时披露互相重叠的口径（「美国」「北美」「非美」），名称也是自拟的。原则只有一条：**选出的地区互不重叠、
加起来等于总营收**，凑不出就不给，由调用方换来源。此前靠名称和金额猜哪项是合计、哪项是美国，四处算错
（TSLA 的美国整行被删、Non-US 与 Australia 算成美国、KO 只有 65.8% 的收入也照算）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

FULL_TOL, PICK_TOL = 0.002, 0.005        # 全体成员 / 选出的一组，与总营收的允许差
MAX_VAGUE, MAX_UNKNOWN = 0.25, 0.25      # 「其他 / 非美」占比超过它就改看经营分部；不认识的超过它就不用
MAX_POOL = 16                            # 参与选组的成员上限（按金额取大的）

NA, LA, CB = "North America", "Central and South America", "Caribbean"
WE, EE = "Western Europe", "Eastern Europe & Russia"
ME, AF, AS, AN = "Middle East", "Africa", "Asia", "Australia & New Zealand"

_ISO = {"US": "UNITED STATES", "CN": "CHINA", "TW": "TAIWAN", "JP": "JAPAN", "GB": "UNITED KINGDOM", "DE": "GERMANY",
        "CA": "CANADA", "MX": "MEXICO", "KR": "KOREA", "HK": "HONG KONG", "IN": "INDIA", "IE": "IRELAND",
        "SG": "SINGAPORE", "AU": "AUSTRALIA", "FR": "FRANCE", "IT": "ITALY", "ES": "SPAIN", "NL": "NETHERLANDS",
        "CH": "SWITZERLAND", "IL": "ISRAEL", "BR": "BRAZIL", "SE": "SWEDEN", "BE": "BELGIUM", "MY": "MALAYSIA",
        "TH": "THAILAND", "VN": "VIETNAM", "PH": "PHILIPPINES", "ID": "INDONESIA", "AT": "AUSTRIA", "DK": "DENMARK",
        "NO": "NORWAY", "FI": "FINLAND", "PL": "POLAND", "CZ": "CZECH REPUBLIC", "TR": "TURKEY", "SA": "SAUDI ARABIA",
        "AE": "UNITED ARAB EMIRATES", "ZA": "SOUTH AFRICA", "AR": "ARGENTINA", "CL": "CHILE", "CO": "COLOMBIA",
        "PE": "PERU", "NZ": "NEW ZEALAND", "RU": "RUSSIA", "PR": "PUERTO RICO", "LU": "LUXEMBOURG", "PT": "PORTUGAL",
        "CR": "COSTA RICA", "HU": "HUNGARY", "GR": "GREECE", "BY": "BELARUS"}
# 表外或写法不同的国家名 → (国家, 所属区域)
_ALIAS = {"US": ("UNITED STATES", NA), "U S": ("UNITED STATES", NA), "USA": ("UNITED STATES", NA),
          "DOMESTIC": ("UNITED STATES", NA), "US MARKET": ("UNITED STATES", NA), "US MARKETS": ("UNITED STATES", NA),
          "UNITED STATES OF AMERICA": ("UNITED STATES", NA), "PRC": ("CHINA", AS), "MAINLAND CHINA": ("CHINA", AS),
          "GREATER CHINA": ("CHINA", AS), "CHINA AND HONG KONG": ("CHINA", AS), "CHINA INCLUDING HONG KONG": ("CHINA", AS),
          "CHINA INCLUDING HK": ("CHINA", AS), "CHINA INCLUDING HONG KONG AND MACAU": ("CHINA", AS),
          "TAIWAN PROVINCE OF CHINA": ("TAIWAN", AS), "SOUTH KOREA": ("KOREA", AS), "KOREA REPUBLIC OF": ("KOREA", AS),
          "REPUBLIC OF KOREA": ("KOREA", AS), "VIET NAM": ("VIETNAM", AS), "RUSSIA": ("RUSSIA", EE),
          "UK": ("UNITED KINGDOM", WE), "UK AND IRELAND": ("UNITED KINGDOM", WE),
          "UNITED KINGDOM AND IRELAND": ("UNITED KINGDOM", WE), "RUSSIAN FEDERATION": ("RUSSIA", EE), "BELARUS": ("BELARUS", EE), "PUERTO RICO": ("PUERTO RICO", CB)}
_NON_US = re.compile(r"(ALL )?(NON US|NON UNITED STATES|FOREIGN|INTERNATIONAL|OUTSIDE (OF )?(THE )?(US|UNITED STATES)|"
                     r"UNITED STATES EXCLUDED|COUNTRIES OUTSIDE OF UNITED STATES|INTERNATIONAL EXCLUDING US)( COUNTRIES)?")
_REST = re.compile(r"(ALL )?OTHER( FOREIGN| INTERNATIONAL| NON US| COUNTRY| GEOGRAPHIC\w*)?( REGIONS?| AREAS?| LOCATIONS?)?|"
                   r"REST OF (THE )?WORLD|ROW")
_REGION_WORDS = ((r"EUROPEAN UNION|(CONTINENTAL|WESTERN|NORTHERN|SOUTHERN) EUROPE", {WE}),
                 (r"(CENTRAL (AND )?)?EASTERN EUROPE|CENTRAL EUROPE", {EE}), (r"EUROPEAN|EUROPE", {WE, EE}), (r"EMEA", {WE, EE, ME, AF}),
                 (r"MIDDLE EAST", {ME}), (r"(NORTH |NORTHERN |SUB SAHARAN )?AFRICA", {AF}),
                 (r"((SOUTH|SOUTHEAST|SOUTHEASTERN|EAST|NORTH|NORTHEAST) )*ASIA( PACIFIC)?|APAC|PACIFIC RIM|PACIFIC", {AS, AN}),
                 (r"AUSTRALASIA|OCEANIA", {AN}), (r"NORTH AMERICA|(UNITED STATES|US) AND CANADA|US CANADA", {NA}),
                 (r"LATIN AMERICA|SOUTH AMERICA|CENTRAL AMERICA", {LA, CB}), (r"CARIBBEAN", {CB}),
                 (r"WESTERN HEMISPHERE|AMERICAS|AMERICA", {NA, LA, CB}))
_EXCEPT = re.compile(r" (?:EXCLUDING|EXCEPT(?: FOR)?|OUTSIDE(?: OF)?|EXCL|OTHER THAN|EX) (?:THE )?")
# 区域 → 取哪个区域的 CRP（EMEA、欧洲按西欧，亚太按亚洲：美国公司在这些地区的收入以发达市场为主）
_CRP_ORDER = (WE, AS, LA, EE, ME, AF, AN, CB)


@dataclass(frozen=True)
class Area:
    kind: str                            # country / region / nonus（非美）/ rest（其他）/ unknown
    country: str = ""
    regions: frozenset = frozenset()
    other: bool = False                  # 「其他亚太」：区域里除已单列之外的部分；国家则指其中一个州
    ex_us: bool = False                  # 「美洲（除美国）」
    without: tuple = field(default=())

    @property
    def vague(self) -> bool:
        return self.kind in ("nonus", "rest", "unknown")


def _words(name: str) -> str:
    """成员名 → 大写单词串：AsiaPacificSegment → ASIA PACIFIC；NonUs、Non-US → NON US。"""
    n = re.sub(r"(Segments?|Operations|Region|Countries|Member)$", "", re.sub(r"^A_", "", str(name)))
    n = re.sub(r"EMEA", " Emea ", n)
    n = re.sub(r"[Nn]on[-_ ]?U\.?[Ss]\.?(?![a-z])", " Non Us ", n)
    n = re.sub(r"([a-z])([A-Z])", r"\1 \2", n)
    n = re.sub(r"([A-Z])([A-Z][a-z])", r"\1 \2", n)
    return " ".join(re.sub(r"[^A-Za-z]+", " ", n.replace("&", " and ")).upper().split())


def classify(name: str, crp: dict) -> Area:
    """一个成员名是什么地方。**整词匹配**，拿不准就是 unknown，不猜。"""
    known, region_of = crp["by_country"], crp["region_of"]

    def country(c: str, reg: str = "") -> Area:
        return Area("country", c, frozenset({region_of.get(c) or reg or "?"}))
    if str(name).startswith("stpr:"):                # 美国州代码：ID 是爱达荷不是印尼，CA 是加州不是加拿大
        return Area("country", "UNITED STATES", frozenset({NA}), other=True)
    if name in _ISO:
        c = _ISO[name]
        return country(c, _ALIAS.get(c, ("", ""))[1])
    s = _words(name)
    if s in _ALIAS:
        return country(*_ALIAS[s])
    if s in known:
        return country(s)
    if _NON_US.fullmatch(s) or re.match(r"(INTERNATIONAL|FOREIGN|NON US) ", s):
        return Area("nonus")
    if _REST.fullmatch(s):
        return Area("rest")
    head, *without = _EXCEPT.split(s)
    if without and (head in _ALIAS or head in known):
        return country(*_ALIAS[head]) if head in _ALIAS else country(head)
    m = re.match(r"(ALL )?(OTHER|REST OF THE|REST OF|REST) ", head)
    left, regions = head[m.end():] if m else head, set()
    for pat, r in _REGION_WORDS:
        if re.search(rf"\b({pat})\b", left):
            regions |= r
            left = re.sub(rf"\b({pat})\b", " ", left)
    if not regions or re.sub(r"\b(AND|THE|OF|INCLUDING|OTHER|REGION|INDIA|JAPAN|CHINA|CANADA)\b", " ", left).split():
        return Area("unknown")
    ex_us = (bool(m) and NA in regions) or any(re.search(r"\b(US|UNITED STATES)\b", x) for x in without)
    return Area("region", "", frozenset(regions), bool(m), ex_us, tuple(without))


def _overlap(a: Area, b: Area) -> bool:
    """两个成员会不会重复计算同一笔收入。非美、其他、不认识的无从判断，交给「加总等于总营收」检验。"""
    if a.vague or b.vague:
        return False
    if a.kind == b.kind == "country":
        if a.other and b.other:                      # 两个不同的州
            return False
        return a.country == b.country or {a.country, b.country} == {"CHINA", "HONG KONG"}
    if not a.regions & b.regions:
        return False
    if a.kind == b.kind:
        return a.other == b.other
    c, r = (a, b) if a.kind == "country" else (b, a)
    return not (r.other or (c.country == "UNITED STATES" and r.ex_us) or any(c.country in x for x in r.without))


def _rate(a: Area, crp: dict) -> tuple[float, str, str]:
    """(CRP, 映射到什么, 国别溢价表里没有的国家名)。"""
    if a.kind == "country":
        if a.country in crp["by_country"]:
            return crp["by_country"][a.country], a.country, ""
        return crp["exus_crp"], f"非美国加权（{a.country}）", a.country
    if a.kind == "region":
        if a.regions == {NA} and (a.ex_us or a.other):         # 北美除美国：以加拿大为主，与 `_split` 同口径
            return crp["by_country"].get("CANADA", crp["exus_crp"]), "CANADA", ""
        if NA in a.regions:
            key, tag = (LA, f"{LA}（除美国）") if a.ex_us or a.other else (NA, NA)
        else:
            key = tag = next(r for r in _CRP_ORDER if r in a.regions)
        if crp["by_region"].get(key) is not None:
            return crp["by_region"][key], tag, ""
    return crp["exus_crp"], "非美国加权", ""


def select(members: dict, total: float, crp: dict, min_cover: float = 1 - PICK_TOL, why: list | None = None) -> dict | None:
    """从可能重叠的成员里选一组：`{rows, cover, vague, unknown, notes, warn}`；凑不出总营收给 None。
    能凑出却因不认识的名称太多而不用时，原因写进 `why`。"""
    pool = sorted((n for n, v in members.items() if v and v > 0), key=lambda n: -members[n])
    if not pool or not total or total <= 0:
        return None
    area = {n: classify(n, crp) for n in pool}
    val, notes = {n: float(members[n]) for n in pool}, []
    chosen = _all_or_subset(pool, val, area, total, min_cover)
    if chosen is None:
        us = [n for n in pool if area[n].country == "UNITED STATES"]
        if len(us) != 1 or val[us[0]] >= total or any(area[n].kind in ("country", "region") for n in pool if n != us[0]):
            return None
        chosen, rest = us, total - val[us[0]]
        parts = [(us[0], val[us[0]], *_rate(area[us[0]], crp)), ("总营收减美国", rest, crp["exus_crp"], "非美国加权", "")]
        notes.append("公司只单列了美国收入，其余按非美国加权")
        vague, unknown = rest / total, 0.0
    else:
        parts = [p for n in chosen for p in _split(n, pool, chosen, val, area, crp)]
        s = sum(val[n] for n in chosen)
        vague = sum(val[n] for n in chosen if area[n].vague) / s
        unknown = sum(val[n] for n in chosen if area[n].kind == "unknown") / s
        if names := [n for n in chosen if area[n].kind == "unknown"]:
            notes.append(f"名称不认识、按非美国加权：{'、'.join(names)}")
    if unknown > MAX_UNKNOWN:
        if why is not None:
            why.append(f"{unknown:.0%} 的收入所在地区名称不认识（{'、'.join(names)}）")
        return None
    s = sum(p[1] for p in parts)
    miss = "、".join(dict.fromkeys(p[4] for p in parts if p[4]))
    rows = [dict(segment=n, weight=v / s, mapped=m, crp=round(c, 5)) for n, v, c, m, _ in sorted(parts, key=lambda p: -p[1])]
    return dict(rows=rows, cover=s / total, vague=vague, unknown=unknown, notes=notes,
                warn=f"国别溢价表里没有 {miss}，按非美国加权" if miss else "")


def _all_or_subset(pool, val, area, total, min_cover):
    every = sum(val.values())
    if len(pool) > 1 and abs(every - total) <= FULL_TOL * total:
        return pool                                  # 全体加总就是总营收：必然互不重叠
    if min_cover < 1 - PICK_TOL and min_cover <= every / total <= 1 + PICK_TOL:
        return pool                                  # 备用来源允许缺一小块
    cand, best = pool[:MAX_POOL], None

    def rec(i, got, s):
        nonlocal best
        if s > total * (1 + PICK_TOL):
            return
        if got and abs(s - total) <= PICK_TOL * total:
            unk = sum(val[n] for n in got if area[n].kind == "unknown") / s
            vag = sum(val[n] for n in got if area[n].vague) / s
            us = any(area[n].country == "UNITED STATES" for n in got)
            score = (unk > 0.05, round(vag, 2), not us, -len(got), abs(s - total))
            if best is None or score < best[0]:
                best = (score, list(got))
        for j in range(i, len(cand)):
            if not any(_overlap(area[cand[j]], area[g]) for g in got):
                rec(j + 1, got + [cand[j]], s + val[cand[j]])
    rec(0, [], 0.0)
    return best[1] if best else None


def _split(n, pool, chosen, val, area, crp) -> list[tuple]:
    """选中的区域里还单列了国家的，拆成「国家 + 区域减国家」：北美 366 − 美国 329 = 加拿大 37。"""
    a = area[n]
    kids = [] if a.kind != "region" or a.other else [
        c for c in pool if c not in chosen and area[c].kind == "country" and area[c].regions <= a.regions
        and not (area[c].country == "UNITED STATES" and a.ex_us) and not any(area[c].country in x for x in a.without)]
    kids = [c for i, c in enumerate(kids) if not any(_overlap(area[c], area[k]) for k in kids[:i])]   # 大中华区已含中国、香港
    if not kids or sum(val[c] for c in kids) >= val[n] * 0.999:
        return [(n, val[n], *_rate(a, crp))]
    out = [(c, val[c], *_rate(area[c], crp)) for c in kids]
    if any(area[c].country == "UNITED STATES" for c in kids) and a.regions == {NA}:
        rate, tag, why = crp["by_country"].get("CANADA", crp["exus_crp"]), "CANADA", ""
    elif any(area[c].country == "UNITED STATES" for c in kids):
        rate, tag, why = _rate(Area("region", "", a.regions, True, True), crp)
    else:
        rate, tag, why = _rate(a, crp)
        tag += "（减已列国家）"
    return out + [(f"{n}（减已列国家）", val[n] - sum(val[c] for c in kids), rate, tag, why)]


def pick(tables: dict, totals: list, crp: dict, min_cover: float = 1 - PICK_TOL, why: list | None = None) -> dict | None:
    """`tables` = {"geo": {成员: 金额}, "segment": {…}}，`totals` 为总营收的各标签取值（优先级从高到低）。

    先看地区轴；没有、凑不出、或「其他」占比太高时看经营分部轴 —— 但分部须基本都是地名。"""
    got = {}
    for axis in ("geo", "segment"):
        cand = [r for t in totals if (r := select(tables.get(axis) or {}, t, crp, min_cover, why if axis == "geo" else None))]
        cand.sort(key=lambda r: any("只单列了美国" in n for n in r["notes"]))
        if cand and not (axis == "segment" and cand[0]["unknown"] > 0.05):
            got[axis] = cand[0]
    geo, seg = got.get("geo"), got.get("segment")
    if geo and seg and geo["vague"] > MAX_VAGUE and seg["vague"] < geo["vague"] - 0.1:
        return dict(seg, axis="segment")
    return dict(geo, axis="geo") if geo else dict(seg, axis="segment") if seg else None
