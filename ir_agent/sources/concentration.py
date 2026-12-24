"""客户与供应商集中度：前五名合计、关联方、第一大（A 股年报）；10% 以上客户与供应商（美股 10-K）。

每个数都带**分母**（收入、应收、采购、应付）—— 分母不同不能互比。三种情况分开：公司给了数字、
公司写明没有、没有取到；「没有取到」不能读成「不集中」。只提供材料，不下判断，也不让流程停下。

两个容易读错的地方（2026-12-24 用真实年报试出来的）：
- 苹果的「VendorOne 45%」是**非贸易应收款**的占比，不是采购集中度；Palantir 的多数标签是地区。
- 有的公司把供应商也标成 `CustomerConcentrationRisk`（XLAB），所以按分母认是客户还是供应商，不看类型标签。
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from ir_agent.ledger import Fact, Method

SIDES = ("客户", "供应商")
FOUND, NONE, PASSAGE, MISSING = "有数字", "公司写明没有", "只有正文", "没有取到"
TOP5, RELATED, FIRST = "前五名合计", "前五名中的关联方", "第一大"
_SIDE_KEY = {"客户": "customer", "供应商": "supplier"}
_WHO_KEY = {TOP5: "top5", RELATED: "related", FIRST: "first"}
_BASE_KEY = {"收入": "rev", "应收账款": "ar", "采购": "purchase", "应付账款": "ap"}


@dataclass(frozen=True)
class Share:
    side: str
    who: str
    pct: Decimal                 # 小数：0.297
    base: str                    # 分母，照公司的说法
    scope: str = ""              # 标签另带的经营分部


@dataclass
class Concentration:
    rows: list[Share] = field(default_factory=list)
    passages: list[str] = field(default_factory=list)      # 10-K 里提到 10% 客户的原话
    none: list[str] = field(default_factory=list)          # 其中写明「没有」的那一边

    def state(self, side: str) -> str:
        if any(x.side == side for x in self.rows):
            return FOUND
        if side in self.none:
            return NONE
        return PASSAGE if side == "客户" and self.passages else MISSING


# ---------- A 股年报 ----------

_N = r"(\d+(?:\.\d+)?)"
_AMT = r"[\d,.]+(?:亿|万|百万|千)?元"
_WORD = {"客户": ("销售", r"(年度销售总额|营业收入|(?:全年|年度)?销售总额)"),
         "供应商": ("采购", r"(年度采购总额|全年采购总额|(?:本)?年采购总额)")}


def _annual_patterns(side: str) -> list[tuple[re.Pattern, tuple[str, str]]]:
    act, base = _WORD[side]
    five = rf"前(?:五|5)(?:名|大){side}"
    return [
        # 沪市：「前五名客户销售额…万元，占年度销售总额29.71%；其中前五名客户销售额中关联方销售额…占年度销售总额0」
        (re.compile(rf"{five}{act}额{_AMT}，占{base}{_N}%[；;]其中{five}{act}额中关联方{act}额{_AMT}，占(?:{base[1:-1]}){_N}"), (TOP5, RELATED)),
        (re.compile(rf"{five}{act}额{_AMT}，占{base}{_N}%"), (TOP5, "")),
        # 深市的表：标签与数字各占一格
        (re.compile(rf"{five}合计{act}金额占{base}比例{_N}%(?:{five}{act}额中关联方{act}额占(?:{base[1:-1]})比例{_N}%)?"), (TOP5, RELATED)),
        # 同时在香港上市的：「本集团对前五大客户的收入合计为…，占本集团营业收入的59.5%。其中，本集团对关联方的收入为…」
        (re.compile(rf"{five}的(?:收入|销售额|采购额)合计为{_AMT}，占(?:本集团|本公司)?{base}的{_N}%(?:（[^）]{{0,20}}）)?"
                    rf"(?:[。；]其中，?(?:本集团|本公司)?对?关联方的(?:收入|销售额|采购额)为{_AMT}，占(?:本集团|本公司)?(?:{base[1:-1]})的{_N}%)?"), (TOP5, RELATED)),
    ]


def _first_row(text: str, side: str) -> Decimal | None:
    """深市「公司前5大客户资料」表的第一行。去掉空白后金额与占比连在一起：金额恒为两位小数，据此切开。"""
    act = _WORD[side][0]
    m = re.search(rf"公司前(?:五|5)(?:名|大){side}资料序号{side}名称{act}额（元）占年度{act}总额比例1(\D{{1,40}}?)[\d,]+\.\d\d{_N}%", text)
    return _pct(m.group(2)) if m else None


def _pct(s: str) -> Decimal | None:
    try:
        v = Decimal(s) / 100
    except InvalidOperation:
        return None
    return v if 0 <= v <= 1 else None


def parse_annual(text: str) -> Concentration:
    """A 股年报全文 → 集中度。应收占比、销售量占比的句子不匹配（分母不是收入或采购）。"""
    t = re.sub(r"\s+", "", text or "").replace("(", "（").replace(")", "）")
    out = Concentration()
    for side in SIDES:
        for pat, whos in _annual_patterns(side):
            if not (m := pat.search(t)):
                continue
            base, *nums = m.groups()
            for who, n in zip(whos, nums):
                if who and n is not None and (v := _pct(n)) is not None:
                    out.rows.append(Share(side, who, v, base))
            if (v := _first_row(t, side)) is not None:
                out.rows.append(Share(side, FIRST, v, base))
            break
    return out


# ---------- 美股 XBRL 标签 ----------

_BENCH = {"SalesRevenueNet": ("客户", "收入"), "RevenueFromContractWithCustomer": ("客户", "收入"), "SalesRevenueProductLine": ("客户", "收入"),
          "AccountsReceivable": ("客户", "应收账款"), "AccountsReceivableBenchmark": ("客户", "应收账款"),
          "TradeAccountsReceivable": ("客户", "应收账款"), "Purchase": ("供应商", "采购"), "PurchasesBenchmark": ("供应商", "采购"),
          "CostOfGoodsTotal": ("供应商", "采购"), "AccountsPayable": ("供应商", "应付账款")}
_WHO, _BENCH_AXIS, _TYPE, _SEG = "MajorCustomersAxis", "ConcentrationRiskByBenchmarkAxis", "ConcentrationRiskByTypeAxis", "StatementBusinessSegmentsAxis"


def _member(q: str) -> str:
    return re.sub(r"Member$", "", q.split(":")[-1])


def parse_instance(xml_text: str) -> Concentration:
    """10-K 实例里最近一个财年的 `ConcentrationRiskPercentage`。地区、固定资产、非贸易应收、上下限一律不收。"""
    from ir_agent.sources.xbrl_instance import _contexts

    root = ET.fromstring(xml_text)
    ctx = _contexts(root)
    got: list[tuple[date, Share]] = []
    for el in root:
        if not el.tag.split("}")[-1].startswith("ConcentrationRiskPercentage") or not (el.text or "").strip():
            continue
        start, end, dims = ctx[el.get("contextRef")]
        d = {k.split(":")[-1]: _member(v) for k, v in dims}
        if (_WHO not in d or set(d) - {_WHO, _BENCH_AXIS, _TYPE, _SEG} or d.get(_BENCH_AXIS) not in _BENCH
                or (start is not None and (end - start).days < 300)):
            continue
        side, base = _BENCH[d[_BENCH_AXIS]]
        try:
            pct = Decimal(el.text.strip())
        except InvalidOperation:
            continue
        if 0 < pct <= 1:
            got.append((end, Share(side, d[_WHO], pct, base, d.get(_SEG, ""))))
    last = max((e for e, _ in got), default=None)
    rows = list(dict.fromkeys(x for e, x in got if e == last))
    return Concentration(rows=sorted(rows, key=lambda x: (SIDES.index(x.side), list(_BASE_KEY).index(x.base), -x.pct)))


# ---------- 美股 10-K 正文 ----------

_SENT = re.compile(r"(?<=[.!?])\s+|\n")
_WHOM = re.compile(r"(?i)\b(?:customers?|distributors?|bottlers?|resellers?)\b")
_TEN = re.compile(r"(?i)\b(?:10|ten)\s*(?:%|percent)")
_NO = re.compile(r"(?i)\bno\s+(?:(?:single|individual|end|one)\s+)*customers?\b")
_REV = re.compile(r"(?i)\b(?:revenues?|sales)\b")
_YEAR = re.compile(r"\b(20\d\d)\b")
MAX_PASSAGES = 5


# 「除了某某没有」「某分部里没有」说明不了整家公司没有；拿不准的只留原句
_BUT = re.compile(r"(?i)\b(?:other than|except|excluding|besides|apart from|aside from|segments?|divisions?|in our)\b")
_TURN = re.compile(r"(?i)[;；]|\b(?:while|whereas|although|though|but|however)\b")


def _says_none(s: str) -> bool:
    """这句话是不是说整家公司没有占收入 10% 以上的客户（占应收账款的不算）。"""
    if _BUT.search(s):
        return False
    return any(_NO.search(x) and _TEN.search(x) and _REV.search(x) for x in _TURN.split(s))


def add_passages(c: Concentration, text: str, year: int, *, early: bool = False) -> Concentration:
    """10-K 正文里提到「10% 客户」的句子原样留下；明说本年没有 10% 收入客户的，记为「公司写明没有」。
    只提往年的不算；「没有**其他**客户」说明另有大客户，也不算。
    `early`：财年在一、二月结束，有的公司把它叫作上一年 —— 上一年的句子也留下，但不据此写「没有」。"""
    for s in _SENT.split(text or ""):
        s = s.strip()
        if not (_WHOM.search(s) and _TEN.search(s)) or len(s) > 600:
            continue
        years = {int(y) for y in _YEAR.findall(s)}
        if years and max(years) < year - early:
            continue
        if s not in c.passages and len(c.passages) < MAX_PASSAGES:
            c.passages.append(s)
        if _says_none(s) and not (years and max(years) < year) and "客户" not in c.none:
            c.none.append("客户")
    return c


# ---------- 入账、渲染、存取 ----------

def _keyed(c: Concentration) -> list[tuple[str, Share]]:
    out, seen = [], set()
    for x in c.rows:
        key = f"conc.{_SIDE_KEY[x.side]}." + (_WHO_KEY[x.who] if x.who in _WHO_KEY else f"{x.who}.{_BASE_KEY[x.base]}")
        if key in seen:
            key += f".{x.scope or len(seen)}"
        seen.add(key)
        out.append((key, x))
    return out


def facts(c: Concentration, period: str, as_of: date, source_id: str) -> list[Fact]:
    return [Fact(key=k, value=x.pct, unit="ratio", period=period, as_of=as_of, source_id=source_id,
                 method=Method.REPORTED) for k, x in _keyed(c)]


def label(key: str) -> str | None:
    p = key.split(".")
    if p[0] != "conc" or len(p) < 3:
        return None
    side = next((s for s, k in _SIDE_KEY.items() if k == p[1]), None)
    if side is None:
        return None
    base = "占年度销售总额或营业收入" if side == "客户" else "占年度采购总额"
    short = {"top5": f"前五名{side}占比（{base}）", "related": f"前五名{side}中关联方占比（{base}）", "first": f"第一大{side}占比（{base}）"}
    if len(p) == 3:
        return short.get(p[2])
    b = next((n for n, k in _BASE_KEY.items() if k == p[3]), "")
    return f"{side} {p[2]} 占{b}比例" + (f"（标签带分部 {p[4]}）" if len(p) > 4 else "")


def render(c: Concentration | None, period: str) -> str:
    """给战略、产业链写作者的材料。数字走账本占位符。"""
    c = c or Concentration()
    lines = ["客户与供应商集中度（代码从年报取数）"]
    keyed = _keyed(c)
    for side in SIDES:
        st = c.state(side)
        if st == FOUND:
            lines += [f"  {side}：{x.who if x.who in _WHO_KEY else x.who + '（年报标签里的称呼）'} 占{x.base} [[{k}@{period}]]"
                      + (f"（标签带经营分部 {x.scope}）" if x.scope else "") for k, x in keyed if x.side == side]
        elif st == NONE:
            lines.append(f"  {side}：公司写明没有占收入 10% 以上的{side}（原话见下）")
        elif st == PASSAGE:
            lines.append(f"  {side}：没有取到占比数字，年报正文提到的原话见下；不能据此说{side}分散。")
        else:
            lines.append(f"  {side}：没有取到前五名{side}占比，不能据此说{side}分散。")
    if c.passages:
        lines += ["  年报原话：", *(f"    「{s}」" for s in c.passages)]
    lines.append("  用法：写到集中度时引用上面的占位符并说清占什么的比例；分母不同（收入、应收、采购、应付）不能互比；"
                 "没有取到就直说没有取到。集中不等于议价弱，要结合合同、依赖程度判断。")
    return "\n".join(lines)


def to_json(c: Concentration) -> dict:
    return {"rows": [{**asdict(x), "pct": str(x.pct)} for x in c.rows], "passages": c.passages, "none": c.none}


def from_json(d: dict) -> Concentration:
    return Concentration([Share(**{**x, "pct": Decimal(x["pct"])}) for x in d.get("rows") or []],
                         list(d.get("passages") or []), list(d.get("none") or []))
