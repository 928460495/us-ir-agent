"""非上市股权（没有可取得市价的股权投资）：按账面计入非经营资产。不依赖其他模块。

此前取了数没有用，落在倒挤的「其他非流动资产」里：不进权益桥，还算作投入资本（英伟达 222.5 亿美元）。
标签本身不含权益法持股；`LongTermInvestments` 是合计，可能已含它与权益法持股，含了就不再移。
账面是年末数，之后的增值没有计入。
"""

from __future__ import annotations

COL = "非上市股权投资"
TAG = "EquitySecuritiesWithoutReadilyDeterminableFairValueAmount"
TOTAL, EQUITY_METHOD = "LongTermInvestments", "EquityMethodInvestments"


def _at(gaap: dict, tag: str, end: str) -> float:
    xs = [x for x in gaap.get(tag, {}).get("units", {}).get("USD", []) if not x.get("start") and x.get("end") == end]
    return max(xs, key=lambda x: x.get("filed", ""))["val"] / 1e6 if xs else 0.0


def reclass(gaap: dict, bal, ends: list[str]) -> tuple[float, str]:
    """把它从「其他非流动资产」移到「长期投资」（资产合计不变）。就地改 `bal`，返回最新一年的 (移动额, 说明)。"""
    def z(e, c):
        v = bal.loc[e, c] if c in bal.columns else None
        return 0.0 if v is None or v != v else float(v)
    got = (0.0, "")
    for e in ends:
        v = z(e, COL)
        if v <= 0:
            got = (0.0, "")
            continue
        total = _at(gaap, TOTAL, e)
        if total > 0 and total >= v + _at(gaap, EQUITY_METHOD, e):
            got = (0.0, f"非上市股权 {v:,.0f} 百万美元已含在长期投资合计里，不另加")
            continue
        if z(e, "其他非流动资产") < v:
            got = (0.0, f"非上市股权 {v:,.0f} 百万美元大于其他非流动资产余额，没有计入，请核对标签")
            continue
        if "长期投资" not in bal.columns:
            bal["长期投资"] = 0.0
        bal.loc[e, "长期投资"] = z(e, "长期投资") + v
        bal.loc[e, "其他非流动资产"] = z(e, "其他非流动资产") - v
        got = (v, f"非上市股权按年末账面 {v:,.0f} 百万美元计")
    return got
