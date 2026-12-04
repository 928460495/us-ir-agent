"""夹层权益（可赎回少数股东权益）进资产负债表与股权桥。

TSLA-1204b（2026-12-04）：特斯拉 2025 年末有 5,800 万美元可赎回少数股东权益（列在负债与权益之间）。
取数与校准已经抽到（`o["mezz"]`），假设页期初平衡校验也算了它，但「3_Balance」没有这一行 ——
资产比「负债 + 权益」多 58，预测期每年都差 58，公式引擎验算失败 30 处，估值被判不可采信。
"""
from conftest import load_cal

import us_verify as V

MEZZ = 58.0


def _cal(mezz: float):
    """AAPL 固件把 mezz 从归母权益挪到夹层权益：资产不变，负债 + 权益 + 夹层权益不变。"""
    cal = load_cal()
    bal = cal["stmts"]["balance"] = cal["stmts"]["balance"].astype(float)
    last = bal.index[-1]
    bal["夹层权益"] = 0.0
    bal.loc[last, "夹层权益"] = mezz
    bal.loc[last, "归母权益"] = float(bal.loc[last, "归母权益"]) - mezz
    bal.loc[last, "权益合计"] = float(bal.loc[last, "权益合计"]) - mezz
    cal["open"]["eq"] -= mezz
    cal["open"]["mezz"] = mezz
    return cal


def _build(tmp_path, cal, name):
    import us_build as B
    path = str(tmp_path / f"{name}_DCF.xlsx")
    B.build(cal, path)
    return path


def test_有夹层权益时资产负债表仍平衡(tmp_path):
    fails, _ = V.verify(_build(tmp_path, _cal(MEZZ), "mezz"), quiet=True)
    assert fails == []


def test_资产负债表有夹层权益一行_预测期保持不变(tmp_path):
    from openpyxl import load_workbook
    ws = load_workbook(_build(tmp_path, _cal(MEZZ), "mezz"))["3_Balance"]
    row = next(r for r in range(1, ws.max_row + 1) if str(ws.cell(r, 1).value or "").startswith("Redeemable"))
    assert "夹层权益" in ws.cell(row, 1).value
    assert f"{row}" in str(ws["G28"].value)                       # 计入负债和权益总计
    assert ws[f"G{row}"].value == f"=F{row}"


def test_股权桥扣除夹层权益(tmp_path):
    _, base = V.verify(_build(tmp_path, _cal(0.0), "base"), quiet=True)
    fails, got = V.verify(_build(tmp_path, _cal(MEZZ), "mezz"), quiet=True)
    assert fails == []
    assert abs((base["eq"] - got["eq"]) - MEZZ) < 1e-6
    assert abs(base["ps"] - got["ps"] - MEZZ / got["sh"]) < 1e-9


def test_三档与蒙特卡洛都扣除夹层权益(tmp_path):
    import us_mc
    path = _build(tmp_path, _cal(MEZZ), "mezz")
    assert V.verify_all_scenarios(path, quiet=True) == []
    out = us_mc.run(path, n=200, seed=7, quiet=True)            # 内部断言 MC 基准 = 确定性模型
    _, dv = V.verify(path, quiet=True)
    assert abs(out["base"] - dv["ps"]) < 1e-6
