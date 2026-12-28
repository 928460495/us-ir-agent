"""8-K → 语料库（美股的「公司公告」）。

交出 `announce.AnnounceResult`，落盘与读回沿用 A 股公告的 `announce.save/load`。

按 8-K 的 item 分档（只排序，不影响引用与核验）:
  - 2.02 业绩发布：正文在附件 EX-99.1（新闻稿），主文档只有一句「见附件」；同一份 8-K 的
    EX-99.2 起（投资者演示、补充数据）各成一篇，rank 2（2026-11-15 加）；
  - 5.02 高管或董事变动：取主文档（2026-11-15 加）；
  - 1.01 / 2.01 等实质事项：取主文档正文；
  - 其余（5.07 投票结果、9.01 单独的附件说明等）：程序性，排除并计数。
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from ir_agent.sources import edgar
from ir_agent.sources.announce import AnnounceResult
from ir_agent.sources.external import Document, Tier
from ir_agent.sources.tenk import html_text

ARCHIVE = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}"
PROMPT_LIMIT = 8000

EARNINGS = "2.02"
ITEM_NAMES = {
    "2.02": "业绩发布", "1.01": "重大协议", "2.01": "资产收购或处置", "2.03": "直接财务义务",
    "2.05": "退出或处置成本", "2.06": "重大减值", "8.01": "其他事项",
    "5.02": "高管或董事变动",
}
TIER_ONE = {"2.02", "1.01", "2.01"}
_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_HREF = re.compile(r'href="([^"]+)"', re.I)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S | re.I)


def _exhibits(index_html: str) -> list[tuple[str, str]]:
    """申报索引页 → [(Type, 文档地址)]。主文档的链接带 /ix?doc= 前缀，去掉。"""
    out = []
    for row in _ROW.findall(index_html):
        cells = _CELL.findall(row)
        href = _HREF.search(row)
        if len(cells) < 4 or not href:
            continue
        kind = re.sub(r"<[^>]+>|&nbsp;", "", cells[3]).strip()
        path = href.group(1).replace("/ix?doc=", "")
        out.append((kind, "https://www.sec.gov" + path if path.startswith("/") else path))
    return out


def _earnings_url(index_html: str) -> str | None:
    ex = _exhibits(index_html)
    for kind, url in ex:
        if kind == "EX-99.1":
            return url
    return next((url for kind, url in ex if kind.startswith("EX-99")), None)


def _other_exhibits(index_html: str, main_url: str) -> list[tuple[str, str]]:
    """业绩 8-K 里主新闻稿以外的 EX-99 附件（按索引页顺序，同一地址只取一次）。"""
    out, seen = [], {main_url}
    for kind, url in _exhibits(index_html):
        if kind.startswith("EX-99") and url not in seen:
            seen.add(url)
            out.append((kind, url))
    return out


PENDING_DAYS = 85              # 最新定期报告的期末之后满一季，才可能有下一季的业绩


def pending_report(sub: dict, as_of: date) -> str:
    """最新一季业绩已用 8-K 发布、定期报告（10-Q / 10-K）还没申报时的时点提示；没有这种情形给空串。

    账本与 TTM 只认定期报告的 XBRL，这段时间里会停在上一季 —— NVDA 2026-11-25：11-17 已发第三季度业绩，
    PE(TTM) 仍算到第二季度，产物里没有任何提示。"""
    r = sub.get("filings", {}).get("recent", {})
    rows = [(r["form"][i], date.fromisoformat(r["filingDate"][i]), (r.get("items") or [""] * (i + 1))[i] or "",
             (r.get("reportDate") or [""] * (i + 1))[i] or "") for i in range(len(r.get("form", [])))]
    rows = [x for x in rows if x[1] <= as_of]
    periodic = max((x for x in rows if x[0] in ("10-Q", "10-K")), key=lambda x: x[1], default=None)
    early = max((x[1] for x in rows if x[0] in ("8-K", "8-K/A")
                 and EARNINGS in [i.strip() for i in x[2].split(",")]), default=None)
    if periodic is None or early is None or early <= periodic[1] \
            or not periodic[3] or (early - date.fromisoformat(periodic[3])).days < PENDING_DAYS:
        return ""
    return (f"{early.isoformat()} 已有业绩类新闻稿（新一季业绩，也可能只是初步数据或产销量），"
            "对应的定期报告（季报或年报）尚未申报："
            f"账本、TTM 与由此算出的倍数仍截至 {periodic[3]}（{periodic[1].isoformat()} 申报），"
            "引用时须写明截止期，并与业绩新闻稿里的最新读数对照")


def gather_us(*, sub: dict, as_of: date, corpus, store, company: str,
              months: int = 12, cache_dir=None) -> AnnounceResult:
    """`cache_dir`：入库的每份申报原文在这里留一个副本（文件名见 `edgar.copy_name`）；不给就不留。"""
    res = AnnounceResult()
    r = sub.get("filings", {}).get("recent", {})
    cik = int(sub.get("cik") or 0)
    start = as_of - timedelta(days=round(months * 30.5))
    pending = bool(pending_report(sub, as_of))
    latest_pr = None                                  # (申报日, EX-99.1 快照号)
    for i, form in enumerate(r.get("form", [])):
        if form not in ("8-K", "8-K/A"):
            continue
        filed = date.fromisoformat(r["filingDate"][i])
        if not start <= filed <= as_of:
            continue
        res.candidates += 1
        items = [x.strip() for x in (r.get("items", [""] * (i + 1))[i] or "").split(",") if x.strip()]
        picked = next((x for x in ITEM_NAMES if x in items), None)
        if picked is None:
            res.rejected += 1
            continue
        acc = r["accessionNumber"][i]
        base = ARCHIVE.format(cik=cik, acc=acc.replace("-", ""))
        idx = None
        try:
            if picked == EARNINGS:
                idx, _ = edgar.get_text(f"{base}/{acc}-index.htm", {}, "sec_8k_index", store)
                url = _earnings_url(idx)
                if url is None:
                    res.fetch_failed += 1
                    res.fetch_failed_reasons.append(f"8-K {acc}（{filed}）：索引页里没有 EX-99 附件")
                    continue
            else:
                url = f"{base}/{r['primaryDocument'][i]}"
            html, sid = edgar.get_text(url, {}, "sec_8k_doc", store)
        except edgar.SecIdentityMissing:
            raise
        except Exception as e:                               # noqa: BLE001
            res.fetch_failed += 1
            res.fetch_failed_reasons.append(f"8-K {acc}（{filed}）：{e.__class__.__name__}")
            continue
        if pending and picked == EARNINGS and (latest_pr is None or filed > latest_pr[0]):
            latest_pr = (filed, sid)
        doc = Document(doc_id=f"sec8k_{acc}", url=url, publisher=company, tier=Tier.COMPANY,
                       title=f"8-K {ITEM_NAMES[picked]}（{filed.isoformat()}）",
                       published=filed, retrieved=as_of, text=html_text(html),
                       prompt_limit=PROMPT_LIMIT, rank=1 if picked in TIER_ONE else 2)
        if corpus.add_if_visible(doc):
            res.docs.append(doc)
            res.picked += 1
            edgar.keep_copy(cache_dir, url, html)
        # 业绩 8-K 里捆绑的其他实质事项（换 CEO、重组、重大协议）在主文档里，EX-99 往往不写
        also = next((x for x in ITEM_NAMES if x in items and x != EARNINGS), None) if picked == EARNINGS else None
        if also:
            _add_main(res, f"{base}/{r['primaryDocument'][i]}", also, acc=acc, filed=filed, as_of=as_of,
                      corpus=corpus, store=store, company=company, cache_dir=cache_dir)
        if idx is not None:
            _add_exhibits(res, idx, url, acc=acc, filed=filed, as_of=as_of, corpus=corpus,
                          store=store, company=company, cache_dir=cache_dir)
    res.pending_8k_sid = latest_pr[1] if latest_pr else ""
    return res


def _add_main(res: AnnounceResult, url: str, item: str, *, acc: str, filed: date, as_of: date, corpus,
              store, company: str, cache_dir=None) -> None:
    """业绩 8-K 的主文档另存一篇，按捆绑的那个事项命名。取失败只记说明。"""
    try:
        html, _ = edgar.get_text(url, {}, "sec_8k_doc", store)
    except edgar.SecIdentityMissing:
        raise
    except Exception as e:                               # noqa: BLE001
        res.fetch_failed += 1
        res.fetch_failed_reasons.append(f"8-K {acc}（{filed}）主文档：{e.__class__.__name__}")
        return
    doc = Document(doc_id=f"sec8k_{acc}_main", url=url, publisher=company, tier=Tier.COMPANY,
                   title=f"8-K {ITEM_NAMES[item]}（{filed.isoformat()}）",
                   published=filed, retrieved=as_of, text=html_text(html),
                   prompt_limit=PROMPT_LIMIT, rank=1 if item in TIER_ONE else 2)
    if corpus.add_if_visible(doc):
        res.docs.append(doc)
        res.picked += 1
        edgar.keep_copy(cache_dir, url, html)


def _add_exhibits(res: AnnounceResult, idx: str, main_url: str, *, acc: str, filed: date,
                  as_of: date, corpus, store, company: str, cache_dir=None) -> None:
    """业绩附件逐个入库。单个附件取失败只记说明 —— 主新闻稿已经入库，不受影响。"""
    for kind, url in _other_exhibits(idx, main_url):
        try:
            html, _ = edgar.get_text(url, {}, "sec_8k_doc", store)
        except edgar.SecIdentityMissing:
            raise
        except Exception as e:                               # noqa: BLE001
            res.fetch_failed += 1
            res.fetch_failed_reasons.append(f"8-K {acc}（{filed}）附件 {kind}：{e.__class__.__name__}")
            continue
        doc = Document(doc_id=f"sec8k_{acc}_{kind}", url=url, publisher=company, tier=Tier.COMPANY,
                       title=f"8-K 业绩附件 {kind}（{filed.isoformat()}）",
                       published=filed, retrieved=as_of, text=html_text(html),
                       prompt_limit=PROMPT_LIMIT, rank=2)
        if corpus.add_if_visible(doc):
            res.docs.append(doc)
            res.picked += 1
            edgar.keep_copy(cache_dir, url, html)
