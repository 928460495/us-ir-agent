"""首年外推规则的历史检验：假装只公布了前 1～3 季，用规则估全年，和后来的实际比。

    python scripts/coverage_check.py --cache DIR     # 先把报表存到 DIR
    python scripts/first_year_check.py DIR

比较现行规则（最近一季同比，逐季打折）与 2026-12-27 之前的规则（年初至今同比）。改 FADE 或外推方式之前先跑这个：平均误差没有变小就不要改。
"""

from __future__ import annotations

import statistics as st
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "us-dcf")]

import us_calibrate as C                                       # noqa: E402


def years(cache: Path) -> list[tuple]:
    """[(公司, 去年四季营收, 去年四季成本, 本年四季营收, 本年四季成本)]，单季都为正才用。"""
    import json
    from datetime import date

    import income_tags as T
    import us_data as D

    def days(k):
        return (date.fromisoformat(k[1]) - date.fromisoformat(k[0])).days

    out = []
    for f in sorted(cache.glob("*.cf.json")):
        g = json.loads(f.read_text(encoding="utf-8"))["facts"].get("us-gaap")
        if not g:
            continue
        g = D.prepare(g)
        both = []
        for tags in ([T.REVENUE, *T._REV], [T.COST, *T._COGS]):          # noqa: SLF001
            facts: dict = {}
            for t in tags:
                one: dict = {}
                for x in g.get(t, {}).get("units", {}).get("USD", []):
                    if "start" in x and x["filed"] >= one.get((x["start"], x["end"]), ("",))[0]:
                        one[x["start"], x["end"]] = (x["filed"], x["val"] / 1e6)
                for k, v in one.items():
                    facts.setdefault(k, v[1])
            both.append(facts)
        rev, cost = both
        fys = sorted((k for k in rev if 350 <= days(k) <= 380 and k in cost), key=lambda k: k[1])

        def quarters(fy):
            qs = sorted(k for k in rev if 80 <= days(k) <= 100 and k[0] >= fy[0] and k[1] < fy[1] and k in cost)
            qs = [k for i, k in enumerate(qs) if not i or k[0] > qs[i - 1][0]]
            if len(qs) != 3:
                return None
            return [[*(s[k] for k in qs), s[fy] - sum(s[k] for k in qs)] for s in both]
        for a, b in zip(fys, fys[1:]):
            if 350 <= (date.fromisoformat(b[1]) - date.fromisoformat(a[1])).days <= 380:
                A, B = quarters(a), quarters(b)
                if A and B and min(map(min, A + B)) > 0:
                    out.append((f.name.split(".")[0], *A, *B))
    return out


def main(argv: list[str]) -> int:
    rows = years(Path(argv[0]))
    print(f"{len({r[0] for r in rows})} 家公司、{len(rows)} 个年度")
    for k in (1, 2, 3):
        for name, kw in (("现行", {}), ("旧规则", {"ytd": True})):
            err = []
            for _, pr, pc, cr, cc in rows:
                q, _why = C.quarterly_estimate(pr, pc, cr[:k], cc[:k], **kw)
                o, _why = C.quarterly_estimate(pr, pc, cr[:k], cc[:k], **({} if kw else {"ytd": True}))
                if q and o:                                    # 两种规则都肯锚定的年度才比
                    err.append((abs(q["fy_rev"] / sum(cr) - 1),
                                abs(q["fy_cogs"] / q["fy_rev"] - sum(cc) / sum(cr)) * 100))
            rv, gm = zip(*err)
            print(f"已公布 {k} 季 {name}（{len(err)} 个年度） 营收误差 平均 {st.mean(rv):.2%} 中位 {st.median(rv):.2%}"
                  f"｜毛利率误差 平均 {st.mean(gm):.2f} 点 中位 {st.median(gm):.2f} 点")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
