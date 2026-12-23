"""美股输入检查：在签假设之前就停，并说清楚原因（2026-12-23）。"""
from datetime import date

import pytest

from ir_agent import dcf
from ir_agent.dcf import DcfUnavailable


def test_有疑点就抛DcfUnavailable():
    with pytest.raises(DcfUnavailable) as e:
        dcf._refuse_bad_inputs("KO", {"input_problems": ["长期债务不见了", "隐含利率 110%"]})
    assert "KO" in str(e.value) and "不出每股价值" in str(e.value)
    assert "长期债务不见了；隐含利率 110%" in str(e.value)


def test_没有疑点不抛():
    dcf._refuse_bad_inputs("KO", {})


def test_蒙特卡洛说明写明观测不足():
    assert "相关系数" in dcf._rho_note({"_rho": 0.0, "_rho_n": 4}) and "4" in dcf._rho_note({"_rho": 0.0, "_rho_n": 4})
    assert dcf._rho_note({"_rho": .5, "_rho_n": 9}) == ""
    assert dcf._rho_note({}) == ""


def test_债务三项进两层对账():
    from ir_agent.dcf_data_us import CORE
    assert {("长期债务", "long_loan"), ("一年内到期债务", "noncurrent_liab_1y"), ("短期借款", "short_loan")} <= {
        (c, k) for _, c, k in CORE}
