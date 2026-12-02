"""本司与同业报价日的 3 天容差（用户 2026-12-02 定）：相差 ≤ 3 个自然日视为同一时点。不联网。"""

from datetime import date, timedelta

import pytest

from ir_agent.periods_spot import QUOTE_WINDOW_DAYS, quote_gap_days, within_quote_window


def test_容差是三天():
    assert QUOTE_WINDOW_DAYS == 3


@pytest.mark.parametrize("gap,ok", [(0, True), (2, True), (3, True), (4, False), (-3, True), (-4, False)])
def test_报价日相差三天以内视为同一时点(gap, ok):
    d = date(2026, 11, 27)
    assert within_quote_window(d, d + timedelta(days=gap)) is ok
    assert quote_gap_days(d, d + timedelta(days=gap)) == abs(gap)
