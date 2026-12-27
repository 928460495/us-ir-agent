"""开工前的检查：这家公司能不能建估值模型。只取报表、不调用模型，不花额度。

此前「不能建模」要到第三步校准时才发现，前两步的额度已经花掉了。这里用的是估值引擎自己的取数和拒绝规则，
不另写一套 —— 两处规则不同，就会出现「开工前说行、第三步又说不行」。

结论分三种：能（ok=True）、不能（ok=False，why 是给人看的一句话）、没查成（ok=None，网络等原因，不拦人）。
行情、利率在第三步才取，它们出问题不在这里报。
"""

from __future__ import annotations

from datetime import date

from ir_agent import dcf


def _said(e: Exception) -> str:
    """引擎的拒绝理由里给人看的部分；「排查：python3 …」那段是写给改代码的人的，去掉。"""
    lines = [x.strip().lstrip("· ") for x in str(e).split("\n\n多半是")[0].splitlines()]
    return " ".join(x for x in lines if x)


def _verdict(ok, why="", notes=()):
    return dict(ok=ok, why=why, notes=list(notes))


def check_us(code: str, as_of: date, facts_doc: dict, sub: dict) -> dict:
    """美股：给定 companyfacts 与 submissions，用估值引擎的规则判断。"""
    from ir_agent.dcf_data_us import pit_us_gaap

    D, C, _, _ = dcf._load_for(code)                              # noqa: SLF001
    try:
        D.assert_non_financial(dcf._us_meta(code, sub))           # noqa: SLF001
        gaap = D.prepare(pit_us_gaap(facts_doc, as_of))
        st = D.statements(gaap, code, splits=[])
        if bad := C.input_problems(gaap, st):
            return _verdict(False, "报表数字有疑点：" + "；".join(bad))
    except D.DataError as e:
        return _verdict(False, _said(e))
    diag = st["diag"]
    return _verdict(True, notes=[*diag.get("取数口径", []), *diag.get("警告", [])])


def check(code: str, as_of: date, store) -> dict:
    """联网取报表再判断。取不到就说没查成，不当作不能。"""
    try:
        from ir_agent.sources import edgar
        info = edgar.resolve_ticker(code, store)
        return check_us(code, as_of, edgar.fetch_companyfacts(info.cik, store)[0],
                        edgar.fetch_submissions(info.cik, store)[0])
    except Exception as e:                                        # noqa: BLE001
        return _verdict(None, f"{type(e).__name__}: {e}"[:300])
