"""即期（行情）期间标签。

市值、股价是**即期量**，跟会计期间没有关系。早期把 market_cap 挂在
period="2025FY" 上，单期运行看不出问题，多期对比时会把今天的市值
错配到某个历史会计期上。用报价日本身作为 period，语义就不可能混淆。
"""

from __future__ import annotations

from datetime import date

SPOT_PATTERN = r"\d{4}-\d{2}-\d{2}"


def spot_period(d: date) -> str:
    return d.isoformat()


def is_spot(period: str) -> bool:
    import re
    return bool(re.fullmatch(SPOT_PATTERN, period))


# 本司与同业报价日相差不超过这么多个自然日，就视为同一时点（用户 2026-12-02 定）。
# 只用于美股可比与相对估值（A 股不改，用户 2026-12-02 定）：美股同业批量行情只有当天价，节假日、时区会让两边错开一两天。
QUOTE_WINDOW_DAYS = 3


def quote_gap_days(a: date, b: date) -> int:
    return abs((a - b).days)


def within_quote_window(a: date, b: date) -> bool:
    return quote_gap_days(a, b) <= QUOTE_WINDOW_DAYS
