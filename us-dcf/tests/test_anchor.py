import pytest

import us_calibrate as C


def test_规则_已公布季度用实际_其余按年初至今同比外推():
    q, why = C.quarterly_estimate([100, 110, 120, 130], [60, 66, 72, 78], [110, 121], [63, 69], ytd=True)
    assert why == "" and q["k"] == 2
    assert q["g_rev"] == pytest.approx(0.1)
    assert q["fy_rev"] == pytest.approx(110 + 121 + 120 * 1.1 + 130 * 1.1)
    g_c = (63 + 69) / (60 + 66) - 1                       # 成本用自己的同比
    assert q["fy_cogs"] == pytest.approx(63 + 69 + 72 * (1 + g_c) + 78 * (1 + g_c))


@pytest.mark.parametrize("prev,cur,frag", [
    ([100, None, 120, 130], [110], "Q2"),
    ([100, 110, 120, -5], [110], "Q4"),
    ([100, 110, 120, 130], [350], "超出"),
    ([100, 110, 120, 130], [], "没有已公布"),
])
def test_规则_不锚定时写明原因(prev, cur, frag):
    q, why = C.quarterly_estimate(prev, [50] * 4, cur, [55] * len(cur))
    assert q is None and frag in why


def test_同比范围与A股一致():
    assert C.G_RANGE == (-0.75, 2.0)


def test_季度数据组装_去年四季由全年减前三季推出():
    from us_data import single_quarters_for
    # 去年 Q1–Q3 有单季事实，Q4 由全年推出；本年已公布两季
    prev, cur = single_quarters_for(q_prev=[100, 110, 120], fy_prev=460, q_cur=[110, 121])
    assert prev == [100, 110, 120, 130] and cur == [110, 121]


def test_本年已满四季时不锚定():
    from us_data import single_quarters_for
    with pytest.raises(ValueError, match="新年报"):
        single_quarters_for(q_prev=[100, 110, 120], fy_prev=460, q_cur=[1, 2, 3, 4])


def _build(tmp_path, cal):
    import us_build as B
    path = str(tmp_path / "AAPL_anchor_DCF.xlsx")
    B.build(cal, path)
    return path


def test_建表后锚定由活公式实现且独立重算一致(tmp_path):
    import us_verify as V
    from conftest import load_cal
    cal = load_cal()
    it = cal["interim"]
    assert it["fy_rev"] and it["k"] == 3
    path = _build(tmp_path, cal)
    inp = V.read_inputs(path)
    assert inp["it"]["sw"] == 1 and inp["it"]["fy_rev"] == pytest.approx(it["fy_rev"])
    fails, _ = V.verify(path, quiet=True)
    assert fails == []


def test_蒙特卡洛在锚定开启时自检通过_首年不加扰动(tmp_path):
    # 接入时发现：us_mc 从未处理首年锚定，关掉随机后复现不出确定性模型（124.56 vs 140.28）
    import us_mc as MC
    from conftest import load_cal
    cal = load_cal()
    path = _build(tmp_path, cal)
    hist = dict(sd_growth=cal["judg"]["g_stats"][1], sd_margin=cal["judg"]["gm_stats"][1],
                rho=cal.get("_rho", 0.0), tax_mean=cal["gen"]["tax"], beta_mean=cal["dcf"]["beta"])
    out = MC.run(path, hist=hist, n=2000, seed=7, quiet=True)
    assert out["p5"] < out["p50"] < out["p95"]


# ── 审查发现：季度按期间对位，满四季不锚定 ─────────────────────────────

def _g(quarters: dict, annual: dict) -> dict:
    """合成 companyfacts：quarters {(start, end): (营收, 成本)}，annual {end: (营收, 成本)}（百万美元）。"""
    rev, cog = [], []
    for (s, e), (r, c) in quarters.items():
        rev.append(dict(start=s, end=e, val=r * 1e6, form="10-Q", filed=e))
        cog.append(dict(start=s, end=e, val=c * 1e6, form="10-Q", filed=e))
    for e, (r, c) in annual.items():
        s = f"{int(e[:4])}-01-01"
        rev.append(dict(start=s, end=e, val=r * 1e6, form="10-K", filed=e))
        cog.append(dict(start=s, end=e, val=c * 1e6, form="10-K", filed=e))
    return {"Revenues": {"units": {"USD": rev}}, "CostOfRevenue": {"units": {"USD": cog}}}


Q24 = {("2024-01-01", "2024-03-31"): (100, 60), ("2024-04-01", "2024-06-30"): (110, 66),
       ("2024-07-01", "2024-09-30"): (120, 72)}
A = {"2023-12-31": (400, 240), "2024-12-31": (460, 276)}
ENDS = ["2023-12-31", "2024-12-31"]


def _anchor(quarters):
    import us_data as UD
    blk = UD.interim_block(_g(quarters, A), ENDS)
    return blk, C.anchor_interim(blk)


def test_正常情形去年第四季由全年推出():
    blk, (it, skip) = _anchor({**Q24, ("2025-01-01", "2025-03-31"): (110, 63)})
    assert blk["q_prev_rev"] == [100, 110, 120, 130] and skip is None and it["k"] == 1


def test_去年缺第二季时按期间对位_不错位成别的季度():
    q = {k: v for k, v in Q24.items() if k[0] != "2024-04-01"}
    q[("2024-10-01", "2024-12-31")] = (130, 78)                 # 10-K 单列了第四季
    blk, (it, skip) = _anchor({**q, ("2025-01-01", "2025-03-31"): (110, 63)})
    assert blk["q_prev_rev"][1] is None and blk["q_prev_rev"][3] == 130
    assert it["fy_rev"] is None and "Q2" in skip


def test_本年缺第二季时不拿第三季顶替():
    cur = {("2025-01-01", "2025-03-31"): (110, 63), ("2025-07-01", "2025-09-30"): (132, 79)}
    blk, (it, skip) = _anchor({**Q24, **cur})
    assert blk["q_cur_rev"] == [110, None, 132] and it["fy_rev"] is None and "Q2" in skip


def test_本年已满四季不锚定也不截断():
    cur = {(s.replace("2024", "2025"), e.replace("2024", "2025")): v for (s, e), v in Q24.items()}
    cur[("2025-10-01", "2025-12-31")] = (140, 84)
    blk, (it, skip) = _anchor({**Q24, **cur})
    assert it["fy_rev"] is None and "新年报" in skip


def test_上游关闭锚定_中期块标不锚定并写明原因():
    import us_calibrate as UC
    itm = {"q_prev_rev": [1, 1, 1, 1], "q_prev_cogs": [1, 1, 1, 1], "q_cur_rev": [1.2, 1.2],
           "q_cur_cogs": [1.1, 1.1], "label": "前 2 个季度"}
    got, why = UC.anchor_interim(itm, enabled=False)
    assert got["fy_rev"] is None and got["fy_cogs"] is None and got["off"] is True
    assert why == UC.ANCHOR_OFF_REASON and "判断项" in why
    assert UC.anchor_interim(None, enabled=False) == (None, None)
    on, why_on = UC.anchor_interim(itm)
    assert on["fy_rev"] is not None and why_on is None and not on.get("off")


# ── 去年同季一次性项目（2026-12-02，NVDA-1127）──────────────────────────────
# 去年参与年初至今同比的某季毛利率，与去年其余三季合计相差 > 5pp、且与本年同季也相差 > 5pp，判为一次性项目：
# 营收照旧按同比外推，未公布季度的营业成本 = 估算营收 ×（1 − 本年已公布季度合计毛利率）。

# NVDA 单季（百万美元，取自 out/NVDA-1127 工作簿第三节）：去年 Q1 毛利率 60.5%（其余三季 73.8%）
NV = dict(pr=[44062, 46743, 57006, 68127], pc=[17394, 12890, 15157, 17034],
          cr=[81615, 96221], cc=[20458, 24079])

# 历史五家：季度数抄自各自工作簿第三节，fy_rev / fy_cogs 是改规则之前的函数结果（冻结值）
HIST_CASES = [
    {'name': '德赛西威', 'pr': [67.9196, 78.5226, 76.9233, 102.2063], 'cr': [64.9518, 84.0577], 'pc': [53.9822, 62.6923, 62.6864, 84.1289], 'cc': [52.8731, 67.7105], 'fy_rev': 331.2794476735531, 'fy_cogs': 272.3178470640971},
    {'name': '牧原', 'pr': [360.6124, 404.0152, 353.2725, 323.5496], 'cr': [298.9367, 295.1664], 'pc': [289.2159, 318.5244, 300.8145, 276.0558], 'cc': [283.4759, 319.9881], 'fy_rev': 1119.9827671196672, 'fy_cogs': 1176.2752134725968},
    {'name': '生益', 'pr': [56.1137, 70.6853, 79.3366, 78.1758], 'cr': [81.4146, 108.8416], 'pc': [42.3092, 51.7048, 57.0077, 58.0248], 'cc': [58.536, 73.3262], 'fy_rev': 426.5964761605375, 'fy_cogs': 293.20453754015364},
    {'name': '茅台', 'pr': [506.0096, 387.884, 390.6435, 403.8439], 'cr': [539.0925, 367.9401, 402.6748], 'pc': [40.6143, 37.1606, 34.0648, 37.0831], 'cc': [55.2073, 39.5303, 41.7196], 'fy_rev': 1721.4645569360355, 'fy_cogs': 181.70281486949625},
    {'name': 'AAPL', 'pr': [124300.0, 95359.0, 94036.0, 102466.0], 'pc': [66025.0, 50492.0, 50318.0, 54125.0], 'cr': [143756.0, 111184.0, 109417.0], 'cc': [74525.0, 56403.0, 54647.0], 'fy_rev': 483371.343110346, 'fy_cogs': 245779.67452872597},
]


def test_一次性项目阈值是五个百分点():
    assert C.ONE_OFF_PP == 0.05


def test_去年同季有一次性项目时成本按本年已公布毛利率外推():
    q, why = C.quarterly_estimate(NV["pr"], NV["pc"], NV["cr"], NV["cc"], ytd=True)
    assert why == "" and q["cogs_mode"] == "ytd_gm"
    assert [o["q"] for o in q["one_off"]] == [1]
    assert q["one_off"][0]["gm"] == pytest.approx(0.605238, abs=1e-6)
    assert q["one_off"][0]["rest_gm"] == pytest.approx(0.737712, abs=1e-6)
    assert q["one_off"][0]["cur_gm"] == pytest.approx(0.749335, abs=1e-6)
    assert q["gm_ytd"] == pytest.approx(0.749561, abs=1e-6)
    assert 1 - q["fy_cogs"] / q["fy_rev"] == pytest.approx(0.749561, abs=1e-6)
    assert q["fy_rev"] == pytest.approx(422901.27, abs=0.01)       # 营收外推不变


@pytest.mark.parametrize("case", HIST_CASES, ids=[c["name"] for c in HIST_CASES])
def test_历史五家不触发且结果逐位不变(case):
    q, _ = C.quarterly_estimate(case["pr"], case["pc"], case["cr"], case["cc"], ytd=True)
    assert q["cogs_mode"] == "yoy" and q["one_off"] == []
    assert (q["fy_rev"], q["fy_cogs"]) == (case["fy_rev"], case["fy_cogs"])


def test_强季节性_本年同季同样偏离时不触发():
    pr, pc = [100, 100, 100, 100], [40, 60, 60, 60]                 # 去年 Q1 60%，其余 40%
    q, _ = C.quarterly_estimate(pr, pc, [110], [45], ytd=True)                # 本年 Q1 59%：同样偏离
    assert q["cogs_mode"] == "yoy" and q["one_off"] == []


@pytest.mark.parametrize("k", [1, 3])
def test_k为1和3时识别照常(k):
    pr, pc = [100, 100, 100, 100], [50, 30, 30, 30]                 # 去年 Q1 50%，其余 70%
    q, _ = C.quarterly_estimate(pr, pc, [120] * k, [36] * k, ytd=True)        # 本年各季 70%
    assert q["cogs_mode"] == "ytd_gm" and [o["q"] for o in q["one_off"]] == [1]
    assert 1 - q["fy_cogs"] / q["fy_rev"] == pytest.approx(0.70)


def test_只检查参与同比的季度_去年未公布季度的偏离不触发():
    pr, pc = [100, 100, 100, 100], [30, 30, 30, 50]                 # 去年 Q4 50%，其余 70%
    q, _ = C.quarterly_estimate(pr, pc, [120, 120], [36, 36], ytd=True)
    assert q["cogs_mode"] == "yoy"


def test_中期块带上外推方式与一次性项目():
    itm = {"q_prev_rev": NV["pr"], "q_prev_cogs": NV["pc"], "q_cur_rev": NV["cr"], "q_cur_cogs": NV["cc"]}
    out, why = C.anchor_interim(itm)
    assert why is None and out["cogs_mode"] == "ytd_gm" and out["one_off"][0]["q"] == 1
    assert out["gm_ytd"] == pytest.approx(0.749561, abs=1e-6)


# ---- #2a（2026-12-02）：工作簿方式行 + IF 公式 + 验算独立识别 ----
US_MODE_LBL = "营业成本外推方式（0=按营业成本最近一季同比 1=按本年已公布季度毛利率）"


def _cal_nv():
    from conftest import load_cal
    cal = load_cal()
    it = cal["interim"]
    it.update(q_prev_rev=NV["pr"], q_prev_cogs=NV["pc"], q_cur_rev=NV["cr"], q_cur_cogs=NV["cc"])
    out, why = C.anchor_interim(it)
    assert why is None and out["cogs_mode"] == "ytd_gm"
    cal["interim"] = out
    return cal


def _rows(ws):
    return {str(ws.cell(r, 1).value).strip(): r for r in range(1, ws.max_row + 1) if ws.cell(r, 1).value}


def test_美股一次性项目时工作簿按方式行用IF公式且独立重算一致(tmp_path):
    import us_verify as V
    from openpyxl import load_workbook
    path = _build(tmp_path, _cal_nv())
    a = load_workbook(path)["1_Assumptions"]
    m = _rows(a)
    assert a.cell(m[US_MODE_LBL], 2).value == 1
    assert "一次性项目" in str(a.cell(m[US_MODE_LBL], 6).value)
    f = str(a.cell(m["→ 隐含全年营业成本"], 2).value)
    assert "IF(" in f and f"B{m[US_MODE_LBL]}=1" in f, f
    it = V.read_inputs(path)["it"]
    assert it["cogs_mode"] == 1
    assert 1 - it["fy_cogs"] / it["fy_rev"] == pytest.approx(0.749561, abs=1e-6)
    fails, _ = V.verify(path, quiet=True)
    assert fails == []


def test_美股方式行与独立重算不一致时验算报出(tmp_path):
    import us_verify as V
    from openpyxl import load_workbook
    path = _build(tmp_path, _cal_nv())
    wb = load_workbook(path)
    a = wb["1_Assumptions"]
    a.cell(_rows(a)[US_MODE_LBL], 2).value = 0
    wb.save(path)
    fails, _ = V.verify(path, quiet=True)
    assert any("营业成本外推方式" in str(f) for f in fails), fails


def test_美股旧工作簿没有方式行时按同比验算不报错(tmp_path):
    import us_verify as V
    from openpyxl import load_workbook
    from conftest import load_cal
    cal = load_cal()
    path = _build(tmp_path, cal)
    wb = load_workbook(path)
    a = wb["1_Assumptions"]
    import us_build as B
    a.cell(_rows(a)[US_MODE_LBL], 1).value = a.cell(_rows(a)[B.FADE_LBL], 1).value = None    # 2026-12-02 之前的样子
    wb.save(path)
    it = V.read_inputs(path)["it"]
    assert it["cogs_mode"] == 0
    aapl = HIST_CASES[-1]                                                                    # 旧规则当时的结果
    assert (it["fy_rev"], it["fy_cogs"]) == pytest.approx((aapl["fy_rev"], aapl["fy_cogs"]), rel=1e-9)


# ---- #2b（2026-12-02）：业绩 8-K 已发、10-Q 未申报的季度用新闻稿实际值 ----
import pathlib

PR_OK = (pathlib.Path(__file__).parent / "fixtures" / "press_release_q3.html").read_text()


def _thousands(html):
    for a in ("115,800", "57,006", "29,200", "15,157", "86,600", "41,849"):
        html = html.replace(a, a + ",000")
    return html.replace("In millions", "In thousands")


def test_新闻稿自检通过时取本季实际():
    import us_data as D
    q, why = D.quarter_from_press_release(PR_OK, prev_rev=57006, prev_cogs=15157)
    assert why == ""
    assert q["rev"] == pytest.approx(115800) and q["cogs"] == pytest.approx(29200)
    assert q["end"] == "2026-10-26"


def test_单位为千时换算成百万且自检照样通过():
    import us_data as D
    q, why = D.quarter_from_press_release(_thousands(PR_OK), prev_rev=57006, prev_cogs=15157)
    assert why == "" and q["rev"] == pytest.approx(115800) and q["cogs"] == pytest.approx(29200)


def test_去年同季列对不上XBRL时不用():
    import us_data as D
    q, why = D.quarter_from_press_release(PR_OK.replace("57,006", "58,006"), prev_rev=57006, prev_cogs=15157)
    assert q is None and "去年同季" in why


def test_缺成本行时不用():
    import us_data as D
    q, why = D.quarter_from_press_release(PR_OK.replace("Cost of revenue", "Other line"), 57006, 15157)
    assert q is None and "营业成本" in why


def test_本季_上季_去年同季三列时按自检认去年同季列():
    import us_data as D
    html = PR_OK.replace("<td>57,006</td>", "<td>90,000</td><td>$</td><td>57,006</td>", 1) \
                .replace("<td>15,157</td>", "<td>25,000</td><td></td><td>15,157</td>", 1)
    q, why = D.quarter_from_press_release(html, prev_rev=57006, prev_cogs=15157)
    assert why == "" and q["rev"] == pytest.approx(115800)


def _pr(cur, prev, end="September 30, 2025", prev_end="September 30, 2024"):
    return ("<p>(In millions)</p><table><tr><td></td><td>Three Months Ended</td></tr>"
            f"<tr><td></td><td>{end}</td><td>{prev_end}</td></tr>"
            f"<tr><td>Total net sales</td><td>{cur[0]}</td><td>{prev[0]}</td></tr>"
            f"<tr><td>Cost of sales</td><td>{cur[1]}</td><td>{prev[1]}</td></tr></table>")


def test_interim_block并入新闻稿那一季_来源标8K():
    import us_data as UD
    cur = {("2025-01-01", "2025-03-31"): (110, 63), ("2025-04-01", "2025-06-30"): (121, 70)}
    blk = UD.interim_block(_g({**Q24, **cur}, A), ENDS, press_release_html=_pr((132, 79), (120, 72)))
    assert blk["n_q"] == 3 and blk["q_cur_rev"] == [110, 121, 132] and blk["q_cur_cogs"] == [63, 70, 79]
    assert blk["cur_src"] == ["10-Q", "10-Q", "8-K"] and blk["pr_note"] == ""
    assert blk["last"] == "2025-09-30" and blk["rev"] == 363
    it, why = C.anchor_interim(blk)
    assert why is None and it["k"] == 3


def test_新闻稿是第四季度时不并入并写明原因():
    import us_data as UD
    cur = {(s.replace("2024", "2025"), e.replace("2024", "2025")): v for (s, e), v in Q24.items()}
    blk = UD.interim_block(_g({**Q24, **cur}, A), ENDS,
                           press_release_html=_pr((150, 90), (130, 78), "December 31, 2025", "December 31, 2024"))
    assert blk["n_q"] == 3 and blk["cur_src"] == ["10-Q"] * 3 and "第四季度" in blk["pr_note"]


def test_新闻稿自检不过时不并入并写明原因():
    import us_data as UD
    cur = {("2025-01-01", "2025-03-31"): (110, 63), ("2025-04-01", "2025-06-30"): (121, 70)}
    blk = UD.interim_block(_g({**Q24, **cur}, A), ENDS, press_release_html=_pr((132, 79), (999, 72)))
    assert blk["n_q"] == 2 and blk["cur_src"] == ["10-Q"] * 2 and "去年同季" in blk["pr_note"]


def test_没有新闻稿时来源全是10Q且无说明():
    import us_data as UD
    cur = {("2025-01-01", "2025-03-31"): (110, 63)}
    blk = UD.interim_block(_g({**Q24, **cur}, A), ENDS)
    assert blk["cur_src"] == ["10-Q"] and blk["pr_note"] == ""


def test_建表时8K季度注明来源_未并入原因写在第三节末尾(tmp_path):
    from openpyxl import load_workbook
    from conftest import load_cal
    cal = load_cal()
    cal["interim"]["cur_src"] = ["10-Q", "10-Q", "8-K"]
    cal["interim"]["pr_note"] = ""
    a = load_workbook(_build(tmp_path, cal))["1_Assumptions"]
    notes = {str(a.cell(r, 1).value): str(a.cell(r, 6).value) for r in range(1, a.max_row + 1)}
    assert "8-K" in notes["本年第3季营业收入"] and "10-Q" in notes["本年第1季营业收入"]
    cal["interim"]["cur_src"] = ["10-Q"] * 3
    cal["interim"]["pr_note"] = "新闻稿去年同季列对不上，不用"
    a = load_workbook(_build(tmp_path, cal))["1_Assumptions"]
    texts = [str(a.cell(r, c).value) for r in range(1, a.max_row + 1) for c in (1, 6)]
    assert any("新闻稿去年同季列对不上" in t for t in texts)


def test_美股方式行被清空时验算报出而不崩溃(tmp_path):
    import us_verify as V
    from openpyxl import load_workbook
    path = _build(tmp_path, _cal_nv())
    wb = load_workbook(path)
    a = wb["1_Assumptions"]
    a.cell(_rows(a)[US_MODE_LBL], 2).value = None
    wb.save(path)
    fails, _ = V.verify(path, quiet=True)
    assert any("营业成本外推方式" in str(f) for f in fails), fails


def test_美股第三节标题随外推方式变化(tmp_path):
    from openpyxl import load_workbook
    ws = load_workbook(_build(tmp_path, _cal_nv()))["1_Assumptions"]
    t = next(str(c.value) for c in ws["A"] if c.value and str(c.value).startswith("三、锚定"))
    assert "营业成本按本年已公布季度毛利率外推" in t and "一次性项目" in t


# ── 现行规则（2026-12-27）：营收与营业成本各按最近一季同比，逐季打九折 ──
def test_现行规则_最近一季同比逐季打折_营收与成本各用各的():
    q, why = C.quarterly_estimate([100, 110, 120, 130], [60, 66, 72, 78], [110, 132], [66, 72.6])
    assert why == "" and q["fade"] == C.FADE == 0.9 and q["cogs_mode"] == "yoy"
    assert (q["g_rev"], q["g_cogs"]) == pytest.approx((0.2, 0.1))
    assert q["est_rev"] == pytest.approx([110, 132, 120 * 1.18, 130 * 1.162])
    assert q["est_cogs"] == pytest.approx([66, 72.6, 72 * 1.09, 78 * 1.081])


def test_现行规则_周期反转时跟着最近一季走():
    pr, pc = [100] * 4, [70] * 4
    now, _ = C.quarterly_estimate(pr, pc, [70, 130], [49, 91])            # 第 1 季 −30%，第 2 季 +30%
    old, _ = C.quarterly_estimate(pr, pc, [70, 130], [49, 91], ytd=True)
    assert old["fy_rev"] == pytest.approx(400) and now["fy_rev"] == pytest.approx(200 + 127 + 124.3)


def test_现行规则_最近一季同比过大时不锚定():
    q, why = C.quarterly_estimate([100, 10, 100, 100], [50, 5, 50, 50], [100, 100], [50, 50])
    assert q is None and "营收最近一季同比 +900.0% 超出" in why
