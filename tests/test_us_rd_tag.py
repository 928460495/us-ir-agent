"""Adobe 的研发费用只报在软件口径标签上：漏取时研发落进其他经营费用，与判断的研发费用率重复扣（ADBE-1213）。"""
import importlib.util
from pathlib import Path

from ir_agent.sources import edgar_facts

TAG = "ResearchAndDevelopmentExpenseSoftwareExcludingAcquiredInProcessCost"


def test_账本与估值层都认软件研发标签():
    assert TAG in edgar_facts._DURATION["rd_expense"] and TAG in edgar_facts.MAPPED_TAGS
    src = (Path(__file__).resolve().parents[1] / "us-dcf" / "us_data.py").read_text(encoding="utf-8")
    assert TAG in src


def test_软件研发标签能取出数():
    doc = {"facts": {"us-gaap": {TAG: {"units": {"USD": [dict(
        start="2024-11-30", end="2025-11-28", val=4294e6, form="10-K", filed="2026-01-15")]}}}}}
    got = [f for f in edgar_facts.parse_companyfacts(doc, "1128", "s") if f.key == "rd_expense"]
    assert got and float(got[0].value) == 4294e6
