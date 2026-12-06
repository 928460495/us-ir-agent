"""因子联网结论的审核者（spec 5.6，提示词稿第十节）。

此前这一环没有模型审核，只有代码机械比对出的 ⚠。现在走统一审核循环（`review_loop`）：

- 草稿 = 撰写者的原稿（`文章:` 行 + `结论:` 行），每行一句，审核者按句号点名；
- **结论里找不到出处的数字、算式核不上、结论被作废，都是代码致命**（不再只是 ⚠），
  数字的出处 = 该结论引用的、已打开的文章正文（`conclusions.number_marks` 同一份）；
- 审核者按每条结论逐项作答（转述；有算式的加算式）；
- 第 2、3 轮撰写者（开着联网）只出补丁，可以补文章行 —— 补文章是 `增 末尾:`，只有审核者
  写了「句：新增」才收（R11）。读数每轮重做，已抓过的文章按网址缓存、不重抓；
- 三轮仍致命 → 升级（亲改 → 第二审核者）→ 仍有争议的**结论保留**并在 `claim` 末尾加标记
  `【待人工裁决：争议记录_因子联网结论.md#<条目>】`，不停下（U9）；门② 有未处理标记拒绝签名。

模块标签 `MODULE`：整个因子阶段共用一份争议记录（一次调用里每个因子各跑一遍循环，
条目名都带因子键，锚点不会重名）。

**不含「隔离墙」一行**（提示词稿第十节末尾）：那属于后面的子项目 B。
"""

from __future__ import annotations

import re

from ir_agent import numcheck
from ir_agent import review_loop as RL
from ir_agent import review_prompts as RP
from ir_agent import sentences as S
from ir_agent.methodology_review import Verdict
from ir_agent.sources import conclusions as C

KINDS = ("转述", "算式", "时效", "分级", "相关")
MODULE = "因子联网结论"
_ART_LINE = re.compile(r"^\s*[-*•]*\s*`?文章\s*[:：]\s*(\d+)", re.M)

# 提示词稿 §1.5、§1.6（分级参照去掉「现价、估值倍数、目标价」一句 —— 那是隔离墙的内容）
REVIEWER_HEAD = """\
你是顶级投行研究部的**督导分析师**（Supervisory Analyst），按报告发布前审阅的标准把关一份
**{subject}**稿子。你的标准是：每个结论都有合理且充分的依据，市场传闻与常识性套话不构成
依据；叙事与数字一致；判断经得起「可能 → 合理 → 很可能」的推敲。你不直接改写，而是逐项
给结论、理由与修改建议 —— 有一项「致命」，撰写者就要按你的建议修改被点名的句子。
代码不做逻辑判定，只把读到的内容、数字与出处核对结果作为事实交给你。
"""

LEVELS = """\
**四级结论**（只能用这四个词）：
- **通过**：逻辑完全正确，资料能够对得上；
- **提醒**：逻辑部分正确，资料对得上，但结论较为牵强；
- **致命**：逻辑完全无法支撑结论；
- **待采集**：逻辑正确，资料尚未采集到。

**分级参照**（同类问题照此定级，不要一律判致命）：
- 致命：结论没有依据或依据与结论方向相反；叙事与数字矛盾；算式的操作数口径、期间、
  量级不一致。
- 提醒：依据单薄但方向正确；偏离历史基率而理由不足；风险或趋势没写全；转述略有夸大。
- 待采集：判断方向对，但检验它所需的数据还没有。
"""

JUDGES = """\
**每类要判什么**（下面用「类别名：」说明，作答时才写成 [类别]）：
- 转述：结论是否忠实于所引文章（附了文章相关段落）；有没有夸大、偷换时间或范围、把几篇文章
  拼出原文没有的判断；机构预测有没有被写成既成事实。
- 算式：派生数字的几个操作数能否放在一起算（同一口径、期间、量级、单位）。
- 时效：文章讲的是不是基期之后的情形（代码标了「资料早于基期」的要看）；数据是不是最近一期。
- 分级：只引财经媒体的结论是否站得住；同一数字有官方口径时是否用了官方口径。
- 相关：结论说的是不是这个因子本身，而不是相近但不同的量。
"""

RULES = "\n".join([REVIEWER_HEAD.format(subject="因子联网结论"), LEVELS, JUDGES,
                   RP.REVIEW_BASIS, RP.REVIEW_NUMBERS, RP.REVIEW_FORMAT])


# ---------- 句号定位 ----------

def locate(draft: str, items: list) -> dict[int, tuple]:
    """每条结论（按 `id`）在稿子里占的句号。一行一句；结论内部若含句号会拆成几句，全部算它的。"""
    sents = S.split(draft)
    spans, pos = [], 0
    for s in sents:
        start = draft.find(s.text, pos)
        start = pos if start < 0 else start
        spans.append((start, start + len(s.text)))
        pos = start + len(s.text)
    out: dict[int, tuple] = {}
    cur = 0
    for c in items:
        at = draft.find(c.src, cur) if c.src else -1
        if at < 0 and c.src:
            at = draft.find(c.src)
        if at < 0:
            out[id(c)] = ()
            continue
        end = at + len(c.src)
        cur = end
        out[id(c)] = tuple(k for k, (a, b) in enumerate(spans, 1) if a < end and b > at)
    return out


def _labels(searched) -> list[tuple]:
    """[(结论, 条目名)]；条目名 = 因子键·结论 i（同一因子内按出现顺序编号）。"""
    seen: dict[str, int] = {}
    out = []
    for c in searched.items:
        seen[c.factor_key] = seen.get(c.factor_key, 0) + 1
        out.append((c, f"{c.factor_key}·结论{seen[c.factor_key]}"))
    return out


_FORMULA = re.compile(r"算式\s*[:：]")


def has_formula(claim: str) -> bool:
    return bool(_FORMULA.search(claim))


def checklist(searched) -> list[tuple[str, str]]:
    """代码生成「必须作答的条目」：每条结论一项转述，有算式的再加一项算式。"""
    out: list[tuple[str, str]] = []
    for c, name in _labels(searched):
        out.append(("转述", name))
        if has_formula(c.claim):
            out.append(("算式", name))
    return out


# ---------- 代码致命项 ----------

def code_issues(raw: str, searched) -> list[Verdict]:
    """每条结论里找不到的数字、核不上的算式；被作废的结论行。

    数字的来源 = 该结论引用的、已打开的文章正文。**一篇都没打开**时来源为空：数字无从核对，
    同样算找不到（让撰写者换一篇打得开的文章、或去掉数字），不放过。"""
    out: list[Verdict] = []
    where = locate(raw, searched.items)
    for c, name in _labels(searched):
        sents = where.get(id(c), ())
        sources = [a.text for a in c.articles if a.opened]
        issues = numcheck.check(c.bare_claim(), sources)
        if not issues:
            continue
        why = "；".join(f"{i.kind}：{i.detail}" for i in issues)
        if not sources:
            why += "（引用的文章代码都没能打开，数字无从核对）"
        out.append(Verdict("代码", f"{name} 数字核对", "致命", why,
                           suggest="数字照抄所引文章里的原数，或去掉这个数字，或改引一篇代码打得开、"
                                   "且确实写了这个数字的文章；算式的操作数也要照抄",
                           sentences=sents, origin="code"))
    lines = [(s.text, k) for k, s in enumerate(S.split(raw), 1)]
    for content, msg in getattr(searched, "dropped_lines", []):
        ks = tuple(k for t, k in lines if content[:40] in t) or ()
        out.append(Verdict("代码", f"结论作废 {content[:24]}", "致命", msg,
                           suggest="补全依据（`依据 <文章编号>`）并保证所引文章有网址、有不晚于研究时点的发布日期；"
                                   "或删掉这一行", sentences=ks[:1], origin="code"))
    return out


# ---------- 给审核者的事实 ----------

def _passages(text: str, claim: str, width: int = 70, limit: int = 3) -> str:
    """文章里与结论数字相关的段落；没有数字或找不到时取开头。"""
    text = re.sub(r"\s+", " ", text or "")
    spots = []
    for n in numcheck.numbers(claim):
        i = text.find(n.rstrip("%"))
        if i >= 0:
            spots.append(i)
    out = []
    for i in sorted(set(spots))[:limit]:
        out.append("…" + text[max(0, i - width): i + width] + "…")
    return "｜".join(out) or text[:2 * width]


def facts(searched, raw: str = "") -> list[str]:
    """逐条结论：引了哪几篇文章（来源分级、日期、打不打得开）、相关段落、代码标的 ⚠。"""
    where = locate(raw, searched.items) if raw else {}
    out: list[str] = []
    for c, name in _labels(searched):
        sents = where.get(id(c), ())
        head = f"{name}" + (f"（S{'、S'.join(map(str, sents))}）" if sents else "")
        out.append(f"{head}：" + ("；".join(
            f"文章 {a.no}《{a.publisher}》{a.published.isoformat()} 分级{a.tier.value}"
            + ("，已打开" if a.opened else f"，打不开（{a.why_not}）") for a in c.articles)))
        for a in c.articles:
            if a.opened:
                out.append(f"  {name} 文章 {a.no} 相关段落：{_passages(a.text, c.bare_claim())}")
        if (flag := c.flags()):
            out.append(f"  ⚠ {flag}")
        if c.dropped:
            out.append(f"  已剔除：{'；'.join(c.dropped)}")
    out += [f"撰写者有行被作废：{d}" for d in searched.dropped]
    return out


# ---------- 构造 Stage、走循环 ----------

def run(writer, judge, *, prompt: str, first_raw: str, factor_label: str, industry: str,
        as_of, base_end, cache: dict, judge2=None, ledger=None):
    """走统一审核循环。`first_raw` 是第 1 轮撰写者的原稿（调用方已读过一遍，所以这里不再调撰写者）。

    返回 `LoopResult`；`loop.view` 是定稿读出的 `Searched`（带 `base_end`）。"""
    seen = {"raw": first_raw}
    texts: dict[str, str] = {}

    def _read(raw):
        got = C.read(raw, as_of, cache)
        seen["raw"] = raw
        for c in got.items:
            c.base_end = base_end
            for a in c.articles:
                if a.opened:
                    texts[a.url] = a.text
        stage.hay = "\n".join(texts.values())        # 审核者引文核对：新补的文章也算
        return got

    materials = (f"**资料**\n因子：{factor_label}\n行业：{industry}\n研究时点：{as_of.isoformat()}"
                 + (f"\n基期末：{base_end.isoformat()}" if base_end else "")
                 + "\n被引文章的相关段落见下面「代码核对出的事实」。\n")
    stage = RL.Stage(
        name="因子联网结论", prompt=prompt, read=_read,
        facts=lambda v: facts(v, seen["raw"]), checklist=checklist,
        code_issues=lambda draft, v: code_issues(draft, v),
        rules=RULES, kinds=KINDS, materials=materials)
    return RL.run(writer, judge, stage, judge2=judge2, ledger=ledger, as_of=as_of,
                  start_draft=first_raw)


def apply_disputes(searched, draft: str, disputes: list) -> None:
    """争议保留结论、在 `claim` 末尾加标记（spec 5.5 U9）。争议涉及的句子落在哪条结论上就标哪条；
    落在文章行上的标在引了那篇文章的结论上；定位不到的标在最后一条结论上。"""
    from ir_agent import escalation as E

    items = searched.items
    if not items:
        return
    where = locate(draft, items)
    lines = [s.text for s in S.split(draft)]
    for d in disputes:
        hit: list = []
        for n in d.sentences:
            hit += [c for c in items if n in where.get(id(c), ())]
            if not hit and 1 <= n <= len(lines) and (m := _ART_LINE.match(lines[n - 1])):
                hit += [c for c in items if any(a.no == m.group(1) for a in c.articles)]
        ids = {id(c) for c in hit}
        for c in [x for x in items if id(x) in ids] or [items[-1]]:
            c.claim += E.MARKER.format(module=MODULE, anchor=d.anchor)
