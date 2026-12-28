# -*- coding: utf-8 -*-
"""美股申报文件的本地副本：公司公告在研报目录里留一份，同业 10-K 指向已有的快照。"""
from datetime import date
from pathlib import Path

from ir_agent.ledger import FactLedger
from ir_agent.sources import edgar, edgar_filings
from ir_agent.sources.external import Corpus, Document, Tier
from ir_agent.sources.manifest import collect_rows
from ir_agent.sources.snapshot import SnapshotStore
from tests.test_edgar_filings_extra import ACC, AS_OF, EARN, EXEC, _sub, fake  # noqa: F401


def _run(tmp_path, rows, folder):
    corpus, store = Corpus(as_of=AS_OF), SnapshotStore(tmp_path / "snapshots")
    edgar_filings.gather_us(sub=_sub(rows), as_of=AS_OF, corpus=corpus, store=store,
                            company="Apple Inc.", cache_dir=folder)
    return corpus, store


def test_每份公告留下原文_清单能点开(fake, tmp_path):  # noqa: F811
    folder = tmp_path / "pdf"
    corpus, store = _run(tmp_path, [EXEC, EARN], folder)
    rows = [r for r in collect_rows(FactLedger(), corpus=corpus, pdf_dir=folder, store=store, code="AAPL")
            if r.kind == "公司公告"]
    assert len(rows) == 3 and len({r.local for r in rows}) == 3
    for r in rows:
        assert Path(r.local).read_text(encoding="utf-8").lstrip().startswith("<")
        assert ACC.replace("-", "") in r.local or "CFO will retire" in Path(r.local).read_text(encoding="utf-8")


def test_不同申报的同名附件不互相覆盖():
    a, b = (edgar.copy_name(f"https://www.sec.gov/Archives/edgar/data/1/{acc}/ex99-1.htm") for acc in ("0001", "0002"))
    assert a != b
    assert edgar.copy_name("http://static.cninfo.com.cn/finalpage/2026-10-12/1225600460.PDF") == "1225600460.PDF"


def test_副本存不下来不影响采集(fake, tmp_path):  # noqa: F811
    (tmp_path / "pdf").write_text("占住了")
    corpus, store = _run(tmp_path, [EXEC], tmp_path / "pdf")
    rows = collect_rows(FactLedger(), corpus=corpus, pdf_dir=tmp_path / "pdf", store=store, code="AAPL")
    assert [r.local for r in rows if r.kind == "公司公告"] == [""]


def test_同业10K指向抓取时的快照(tmp_path):
    store, url = SnapshotStore(tmp_path), "https://www.sec.gov/Archives/edgar/data/2/0003/pep.htm"
    corpus = Corpus(as_of=AS_OF)
    corpus.add(Document(doc_id="p", url=url, title="PEP 10-K", publisher="PEPSICO", tier=Tier.COMPANY,
                        published=date(2026, 2, 3), retrieved=AS_OF, text="x", channel="peer_filing"))
    local = lambda: [r.local for r in collect_rows(FactLedger(), corpus=corpus, store=store) if "同业披露" in r.kind]
    assert local() == [""]
    from datetime import datetime
    sid = store.save(source="sec_10k_peer", payload="<html/>", url=url, fetched_at=datetime.now())
    edgar._cache_index_put(store, "sec_10k_peer", url, datetime.now(), sid)
    assert local() == [str(store.path_for(sid))]
