"""接 ashare-dcf —— 估值交给专门的三表 DCF 建模系统。

**为什么不自己算。** 本项目原先那套 DCF 只有 fcf_base、增速、WACC、永续
四个量，三张表压成几个汇总项，毛利率、费用率、资本开支率这些驱动因子根本
没有落脚处 —— 战略分析识别出的六条不确定性里有三条接不上，情景分析只能
在三个旋钮上打转。

ashare-dcf 是完整的三表联动模型: 逐科目预测、资产负债表强制平衡、
**用公式引擎实跑验算**（不是自己算一遍对答案，是把 xlsx 交给 formulas
引擎跑出来比对）、三档情景、蒙特卡洛、健全性警告。这不是本项目该重写的
东西。

**接通时必须守住两件事，它们都是静默出错的入口。**

一、**两套数据源。** 本项目有账本: 双源交叉验证、逐条可溯源到接口响应、
    带披露日的时点守卫。ashare-dcf 有自己的取数（ashare_data.py）。同一家
    公司的同一年营收，两边各取一次 —— 一旦不一致，研报正文写一个数、估值
    模型用另一个数，而没有任何地方会报错。这与此前「权益乘数 1.77 对 1.94」
    是同一类问题，只是跨了系统边界。因此**逐科目交叉核对并把差异报出来**。

二、**as_of。** 本项目所有取数都过时点守卫，回测时 as_of 可以是过去某天。
    ashare-dcf 取的是**当日**行情与最新报表 —— 在 as_of 早于今天的口径下，
    它用的是未来信息。这不是它的缺陷（它本就为「今天做一份模型」而设计），
    但两者接在一起时必须说出来，否则就是一个不报错的未来函数。
"""

from __future__ import annotations

import importlib
import os
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from ir_agent.ledger import Fact, FactLedger, LookAheadError, Method
from ir_agent.market import money_unit

# ashare-dcf 的位置。默认取本仓库内的 ashare-dcf/（2026-10 并入，此前是同级目录），
# 可用环境变量覆盖。
ENV_DIR = "ASHARE_DCF_DIR"
DEFAULT_DIR = Path(__file__).resolve().parent.parent / "ashare-dcf"
# 美股引擎 us-dcf（2026-10 并入，金额以百万美元计）。同一流程驱动两个引擎，见 `_load_for`。
ENV_DIR_US = "US_DCF_DIR"
DEFAULT_DIR_US = Path(__file__).resolve().parent.parent / "us-dcf"

# 预测期：第 1–5 年判断项，其后为过渡期，按规则向稳态收敛（工作簿活公式）。过渡期五年；护城河判为宽时十年
HORIZON, HORIZON_WIDE = 10, 15

YI = Decimal("100000000")          # ashare-dcf 以亿元计，账本以元计

# 交叉核对的容忍度。两边取的是同一份公告数字，**差异只会来自口径或单位**，
# 不会来自舍入 —— 因此门槛设得很紧，宁可多报也不放过。
XCHECK_TOL = Decimal("0.005")

# 账本字段 → (报表, 新浪报表里的科目名)。
# 科目名取自 ashare_calibrate 实际使用的那几个 —— 不同公司列名略有出入，
# 因此给出候选并逐个试，取不到就跳过而非误报。
XCHECK_ITEMS = (
    ("revenue", "income", ("营业总收入", "营业收入")),
    ("net_profit", "income", ("净利润",)),
    ("net_profit_attr_parent", "income", ("归属于母公司所有者的净利润",)),
    ("total_assets", "balance", ("资产总计",)),
    ("total_liabilities", "balance", ("负债合计",)),
)


# 每股内在价值与现价允许相差的倍数。超过它先怀疑数据，不怀疑市场。
#
# 阈值取 10 倍（及其倒数）: DCF 算出三倍空间是罕见但真实的结论，而量级
# 错位造成的偏差是成百上千倍，两者之间有好几个数量级的空隙。**这道网
# 宁可宽也不能在真结论上响** —— 一个经常误报的告警会被人学会忽略，那时
# 它连真错误也拦不住了。
SCALE_TOL = Decimal(10)


# 工作簿「股数 × 现价」与账本独立来源市值的相对差在此以内，就认定股数与单位没错（摊薄与在外股数本来
# 就差几个百分点，股权激励多的公司更大）。
CAP_AGREE_TOL = Decimal("0.15")


def _cap_rel_diff(shares_mn: Decimal, price: Decimal, ledger, as_of: date) -> Decimal | None:
    """工作簿市值（摊薄股数 × 现价）与账本 market_cap（现价 × EDGAR 在外股数）的相对差。
    账本没有市值时返回 None。现价同源，这项核对检验的是股数与单位 —— 正是量级错位的病因。"""
    if ledger is None or shares_mn <= 0 or price <= 0:
        return None
    caps = [f for (k, _p), fs in getattr(ledger, "_facts", {}).items() if k == "market_cap"
            for f in fs if f.as_of <= as_of]
    if not caps:
        return None
    cap = max(caps, key=lambda f: (f.period, f.as_of)).value
    ours = shares_mn * Decimal(10) ** 6 * price
    return abs(cap - ours) / ours


def _scale_warnings(ps: Decimal, price: Decimal, money: str = "元",
                    cap_rel_diff: Decimal | None = None) -> list[str]:
    """每股内在价值与现价差一个数量级以上 —— 先查数据。

    **实测事故（生益科技 600183）。** 取数降级到腾讯通道，那条分支把换手率
    当成总股本读走，总股本从 24.29 亿股变成 0.000147 亿股，每股内在价值
    算出 25,077,036 元（现价 129.96）。根因已在 ashare-dcf 的
    `_check_quote` 修掉，这里是**不依赖病因的第二道网**: 上游那条对的是
    取数口径，拦不住建模层的单位错位；这条对的是最终输出，它不知道错在
    哪，但知道结果不可信。一道网只在它所在的那一层有效。
    """
    if price <= 0 or ps <= 0:
        return []
    r = ps / price
    if r <= SCALE_TOL and r >= 1 / SCALE_TOL:
        return []
    if cap_rel_diff is not None and cap_rel_diff <= CAP_AGREE_TOL:
        # PLTR 2026-11-16（用户选 A）：PE 上百倍的标的，DCF 与现价差一个数量级是真结论，不是取数错。
        # 股数 × 现价已与独立来源市值对上，就不再说「不可采信」，但偏差仍要醒目地说出来。
        return [f"每股内在价值 {ps:,.2f} {money}与现价 {price:,.2f} {money}相差 {r:,.4g} 倍"
                f"（超过 {SCALE_TOL} 倍）。股数 × 现价与独立来源市值相差 {cap_rel_diff:.1%}，"
                "股数与单位无误 —— 偏差来自判断项与市场定价的差距：市场隐含的增长远高于本次"
                "判断项，或判断项过于保守。请对照市场隐含增速复核判断项，不要把它读成取数错误。"]
    unit_hint = ("在外股数、拆股还原、百万美元口径" if money == "美元" else "总股本、币种、万元/亿元")
    cell = "摊薄股数（百万股）" if money == "美元" else "总股本（亿股）"
    return [f"每股内在价值 {ps:,.2f} {money}与现价 {price:,.2f} {money}相差 "
            f"{r:,.4g} 倍（超过 {SCALE_TOL} 倍）—— **本结果不可采信**，"
            f"这种量级的偏差几乎总是取数或单位错位（{unit_hint}），"
            f"而不是市场定价错误。请先核对工作簿「{cell}」与现价。"]


# 终值占 EV 的退化阈值。超过它，明确期对估值的贡献已经可以忽略 ——
# DCF 退化成 `FCFF终/(WACC−g)` 一个公式，五年三表预测对结果毫无影响，
# 而那五年正是全部判断项的用处所在。
#
# 实测（生益科技 2026-10-06）: 判断项给出五年 8 倍营收，资本开支占营收
# 15–19%，明确期 FCFF 现值只剩 2.26 亿、终值占 **100.0%**，而终端照样印出
# 「空间 +41.0%」、研报照样产出。
#
# 取 0.98 而不是 1.0: 占到 98% 与占满 100% 在性质上没有差别，而浮点与
# 四舍五入会让「实际上的退化」显示成 99.x%。茅台 87.8%、生益 b6 轮 83.9%
# 都是真实可用的结果，必须不触发 —— 一个常响的「不可采信」会被学会忽略。
TERMINAL_DEGENERATE = Decimal("0.98")


def _terminal_warnings(share: Decimal) -> list[str]:
    """终值占 EV 高到使明确期无意义 —— 先查假设，不要读这个点估值。"""
    if share < TERMINAL_DEGENERATE:
        return []
    return [f"终值占企业价值 {share:.1%}（≥{TERMINAL_DEGENERATE:.0%}）—— "
            "**本结果不可采信**：明确期现金流对估值的贡献已可忽略，DCF 退化"
            "成一个终值公式，五年预测与全部判断项对结果不再有影响。"
            "通常是增速与资本开支把明确期现金流吃光所致，请回到判断项"
            "（营收增速、资本开支/营收）而不是读这个点估值。"]


def _with_scale_check(res: "DcfResult", cap_rel_diff: Decimal | None = None) -> "DcfResult":
    """把量级告警插到 warnings 最前面。

    排在其它健全性告警前面: 数要是根本不对，后面那些告警都是在给一个错的
    模型体检 —— 与 `_readback_check` 同一条道理。
    """
    w = _scale_warnings(res.value_per_share, res.price, money=money_unit(res.code),
                        cap_rel_diff=cap_rel_diff)
    if w:
        res.warnings = w + list(res.warnings)
    return res


class DcfUnavailable(Exception):
    """拿不到 ashare-dcf，或它拒绝为本标的建模。"""


@dataclass
class DcfResult:
    code: str
    workbook: str
    price: Decimal
    value_per_share: Decimal
    wacc: Decimal
    terminal_roic: Decimal
    reinvest_rate: Decimal
    terminal_share: Decimal          # 终值占 EV
    verified: bool                   # 公式引擎是否实跑通过
    # 估值时点。**summary() 写占位符要用它拼 @period。** to_facts 以
    # `as_of.isoformat()` 作为期间把 valuation.* 落进账本，而替换机制
    # （citation.REF_RE）硬性要求 `[[key@period]]` 两段——此前 summary()
    # 拿不到时点、只写了 `[[valuation.wacc]]`，于是那些占位符压根不被
    # 识别为占位符，一路原样漏进最终研报（600584 端到端实测：交付的
    # report.md 里整个估值段落是六个未替换的占位符，而真实数字只出现在
    # 终端摘要里）。产出端与消费端对同一个契约的格式约定必须一致。
    as_of: date | None = None
    warnings: list[str] = field(default_factory=list)
    crosscheck: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # 首年被锚定覆盖的说明（`_anchor_note`）。它同时在 warnings 里进终端；
    # 单列出来是给研报附录用的——研报正文一直按批准值讲首年。
    anchor_note: str = ""
    # 本次锚定的外推规则与越界疑点（`anchor_report_bits`，#2c 2026-12-02）。疑点与 anchor_note 分开：
    # anchor_note 非空表示「批准值没进模型」，疑点与此无关，混在一起会被说成首年被覆盖。
    anchor_rule: str = ""
    anchor_doubt: str = ""
    # 折现率输入的告警、说明与给撰写者的要求（`rate_inputs`，2026-12-22）；告警同时在 warnings 里进摘要与看板
    rate_alerts: list[str] = field(default_factory=list)
    rate_infos: list[str] = field(default_factory=list)
    rate_prompt: str = ""
    # 模型实际用于 WACC 的 β（ashare-dcf：五年对上证综指回归 + Blume 调整）。
    # 研报谈 WACC 时必须引用它，而不是账本里另一个口径的 `beta`——生益科技
    # 研报曾写「WACC 9.84% 依赖的 β 为 1.84」，而 9.84% 是用 1.3717 算的。
    beta: Decimal = Decimal(0)
    # 蒙特卡洛分布摘要（`_monte_carlo`）。空 = 没跑或没跑成 —— 此时不落账本、
    # 不进摘要，原因在 warnings 里。
    mc: dict = field(default_factory=dict)
    # DCF 三档每股价值（键 bear / base / bull）。验算未全部通过时为空 —— 相对估值页的
    # 足球场图要画三档，不能拿一个没验算过的数去画。
    # 有判断项时（第二批第 3 项起）：悲观、乐观 = 约十次里最差、最好的一次（`spread`）；算不出时只剩 base。
    scenario_ps: dict = field(default_factory=dict)
    # 压力情形：所有判断项同时最差、最好（键 bear / bull）—— 就是第 3 项之前的悲观、乐观。
    stress_ps: dict = field(default_factory=dict)
    # `spread.compute` 的结果：收窄比例、单项影响、同组相关系数改成 0 与 0.6 时的取值。空 = 没有判断项或没算出
    spread: dict = field(default_factory=dict)
    # 加回 SBC 口径的每股价值（美股，验算通过才算）。**只用于与卖方「调整后」口径对账**，主结论用
    # GAAP 口径的 value_per_share（spec 2026-11-16 C；PLTR SBC 约占营收 15%，卖方普遍加回）。
    value_per_share_sbc_addback: Decimal | None = None
    # 第 10 年算出来的回报率低于长期资本成本、却假设以后有超额回报时的一句提示（`moat_evidence`，只提示）
    moat_hint: str = ""
    # 终值 WACC（终值 Beta 向 1，2026-11-16）。终值 ROIC 要与它比，不是与明确期 WACC 比 —— PLTR 研报曾写「终值
    # ROIC 10.40% 低于 WACC 10.92%，不创造超额价值」，实际终值 WACC 8.40%，ROIC 高出 2%（2026-11-17）。
    wacc_term: Decimal | None = None
    # 非经营性金融资产（财务公司等）净额，单位元（A 股；spec 2026-11-20）。茅台验收：研报写「净额已加回，其数额
    # 未列入可引事实，故不在此复述」—— 不进账本，撰写者就引用不了。
    nonop_fin_net: Decimal | None = None
    # 年报「研发投入」表（A 股，spec 2026-11-24-rd-capitalization §4.6）：研发投入、资本化金额（元）与资本化率。
    # 公司自行资本化比例是盈利质量信号；取不到为 None，不落账本。
    rd_total: Decimal | None = None
    rd_capitalized: Decimal | None = None
    rd_cap_rate: Decimal | None = None
    # 研发资本的摊销年限与历史是否覆盖「年限 + 1」年（两个市场；终审 I3）
    rd_life: Decimal | None = None
    rd_complete: bool | None = None
    years: int = HORIZON

    @property
    def upside(self) -> Decimal | None:
        if self.price <= 0:
            return None
        return self.value_per_share / self.price - 1

    def summary(self) -> str:
        from ir_agent.market import is_us

        us = is_us(self.code)
        lines = [f"DCF 估值（{'us-dcf' if us else 'ashare-dcf'} 三表模型，{Path(self.workbook).name}）"]
        if self.verified:
            lines.append("  ✓ 公式引擎实跑验算通过")
        else:
            lines.append("  ✗ **公式引擎验算未通过 —— 结果不可采信**")
        # 期间必须与 to_facts 落账本时用的一致（as_of.isoformat()），
        # 否则 REF_RE 匹配不上、占位符不会被替换。
        per = self.as_of.isoformat() if self.as_of else ""
        at = f"@{per}" if per else ""
        lines.append(f"  每股内在价值 [[valuation.value_per_share{at}]]　"
                     f"现价 [[valuation.price{at}]]")
        # 写中文数字：这一行进研报提示词，阿拉伯数字会被裸数字审计判掉
        long = self.years > HORIZON
        lines.append(f"  预测期{'十五' if long else '十'}年：第一至五年为人批准的判断项；第六至{'十五' if long else '十'}年为过渡期"
                     f"{'（护城河判为宽，过渡期十年）' if long else ''}，营收增速线性回落到永续增长率、毛利率与费用率线性收敛到"
                     "稳态值" + ("，资本开支、税率、折现率同步走到终值水平" if us else "") + "；终值 ROIC 收敛至终值 WACC 加溢价，"
                     + ("终值 Beta 限在零点八至一点二" if us else "终值 Beta 向一收敛"))
        lines.append(f"  WACC [[valuation.wacc{at}]]　终值 ROIC "
                     f"[[valuation.terminal_roic{at}]]　"
                     f"终值占企业价值 [[valuation.terminal_share{at}]]")
        if self.wacc_term is not None:
            lines.append(f"  终值 WACC [[valuation.wacc_term{at}]]（终值 ROIC 应与终值 WACC 比，"
                         "不是与上面明确期的 WACC 比 —— 高于终值 WACC 即终值期新增投资创造价值）")
        if self.rd_life is not None:
            cov = ("研发历史覆盖摊销期" if self.rd_complete else
                   "研发历史年数不足摊销期加一年，研发资本偏低、研发资本化 ROIC 偏高")
            rate = (f"；公司自行资本化的比例 [[valuation.rd_cap_rate{at}]]（年报「研发投入」表），"
                    "比例越高、当期利润里被推迟的研发费用越多" if self.rd_cap_rate is not None else "")
            lines.append(f"  研发：费用化部分按 [[valuation.rd_life{at}]] 摊销资本化（只影响 ROIC 与投入资本，"
                         f"不改现金流）；{cov}{rate}")
        if self.nonop_fin_net:
            lines.append(f"  非经营性金融资产（财务公司等）净额 [[valuation.nonop_fin_net{at}]] 已按账面在股权桥加回"
                         "（拆出资金、买入返售、债权投资等，减吸收存款；不随营收增长、不进营运资本）")
        # 期限写中文数字：这一行进研报提示词，照抄阿拉伯数字会被裸数字审计判掉。
        bench = "五年日度对标普 500 回归" if us else "五年对上证综指回归"
        lines.append(f"  WACC 所用 β [[valuation.beta{at}]]（{bench}，Blume 调整）")
        if self.value_per_share_sbc_addback is not None:
            lines.append(f"  加回股权激励口径（仅用于与卖方「调整后」口径对账；主结论用上方 GAAP 口径）："
                         f"每股 [[valuation.value_per_share_sbc_addback{at}]]")
        if self.stress_ps and self.spread:
            from ir_agent import spread as SP
            lines += SP.summary_lines(at, self.spread["borrowed"])
        elif self.stress_ps:
            lines.append(f"  压力情形（所有判断项同时最差或最好）：[[valuation.dcf_stress_bear{at}]] 至 "
                         f"[[valuation.dcf_stress_bull{at}]]；本次没有算出悲观、乐观，不要把压力情形写成悲观、乐观")
        elif self.scenario_ps:
            lines.append(f"  DCF 三档（人批准的悲观／中性／乐观）：悲观 [[valuation.dcf_bear{at}]]　"
                         f"中性 [[valuation.dcf_base{at}]]　乐观 [[valuation.dcf_bull{at}]]")
        if self.mc:
            # 波动取公司历史，不是门③ 批准的三档 —— 两者回答的问题不同，摘要里就要说开。
            lines.append(
                f"  蒙特卡洛（模拟 [[valuation.mc_paths{at}]]；波动取公司历史"
                f"波动，不是人批准的悲观／乐观三档）：P50 [[valuation.mc_p50{at}]]　"
                f"均值 [[valuation.mc_mean{at}]]　P5 [[valuation.mc_p5{at}]]　"
                f"P95 [[valuation.mc_p95{at}]]　内在价值高于现价的概率 "
                f"[[valuation.mc_p_above{at}]]")
            if self.mc.get("tornado"):
                lines.append(
                    "  龙卷风（各变量 P10–P90 摆幅的一半，影响最大的前三项）："
                    + "、".join(f"{name} ±[[valuation.mc_swing_{i}{at}]]"
                               for i, (name, _) in enumerate(self.mc["tornado"], 1)))
        for x in self.notes:
            lines.append(f"  · {x}")
        for x in self.crosscheck:
            lines.append(f"  ⚠ 与账本对不上：{x}")
        for x in prompt_warnings(self.warnings, self.rate_alerts):
            lines.append(f"  ⚠ {x}")
        return "\n".join(lines)


def _load(dirpath: Path):
    if not dirpath.is_dir():
        raise DcfUnavailable(
            f"未找到 ashare-dcf（{dirpath}）。"
            f"可用环境变量 {ENV_DIR} 指定它的位置。")
    if str(dirpath) not in sys.path:
        sys.path.insert(0, str(dirpath))
    try:
        import ashare_build as B
        import ashare_calibrate as C
        import ashare_data as D
        import ashare_verify as V
    except ImportError as e:
        raise DcfUnavailable(f"ashare-dcf 无法导入：{e}") from e
    return D, C, B, V


def _load_us(dirpath: Path):
    if not dirpath.is_dir():
        raise DcfUnavailable(f"未找到 us-dcf（{dirpath}）。可用环境变量 {ENV_DIR_US} 指定它的位置。")
    if str(dirpath) not in sys.path:
        sys.path.insert(0, str(dirpath))
    try:
        import us_build as B
        import us_calibrate as C
        import us_data as D
        import us_verify as V
    except ImportError as e:
        raise DcfUnavailable(f"us-dcf 无法导入：{e}") from e
    return D, C, B, V


def _sbc_addback_ps(workbook: str, V=None) -> Decimal | None:
    """同一工作簿输入、「SBC 加回开关」置 1 独立重算一次的每股价值（美股）。算不出返回 None，不抛。"""
    try:
        if V is None:
            V = _load_us(Path(os.environ.get(ENV_DIR_US) or DEFAULT_DIR_US))[3]
        inp = V.read_inputs(workbook)
        inp["dcf"] = dict(inp["dcf"])
        inp["dcf"]["SBC 加回开关（0=费用化 1=加回）"] = 1.0
        return Decimal(str(V.recompute(inp)[1]["ps"]))
    except Exception:                                   # noqa: BLE001
        return None


def _load_for(code: str, dirpath: Path | None = None):
    """按代码选引擎：6 位数字 → ashare-dcf，其余 → us-dcf。两者交出同名同语义的四个模块。"""
    from ir_agent.market import is_us

    if is_us(code):
        return _load_us(dirpath or Path(os.environ.get(ENV_DIR_US) or DEFAULT_DIR_US))
    return _load(dirpath or Path(os.environ.get(ENV_DIR) or DEFAULT_DIR))


def _us_meta(code: str, sub: dict) -> dict:
    """us-dcf 的公司元数据，取自 ir-agent 已落快照的 submissions（不让引擎再直连 SEC）。"""
    from ir_agent.sources.edgar import normalize_ticker, pad_cik

    return dict(cik=pad_cik(sub.get("cik") or 0), ticker=normalize_ticker(code),
                name=sub.get("name") or code, sic=str(sub.get("sic") or ""),
                sic_desc=sub.get("sicDescription") or "", fye=sub.get("fiscalYearEnd") or "",
                exchange=(sub.get("exchanges") or [None])[0])


RATE_KEY = {True: ("rate.ust_10y", "FRED DGS10（账本）"), False: ("rate.cgb_10y", "东财国债收益率（账本）")}
RATE_MAX_AGE = 14               # 账本里的利率超过这么多天没有新值就不用，让引擎自己取


def ledger_rate(ledger, key: str, as_of: date, source: str, max_age: int | None = RATE_MAX_AGE) -> dict | None:
    """账本里分析时点看得到的最新一条利率 → 引擎的 `rf` 入参；没有或过旧给 None。

    研报正文引用的就是这一条 —— 估值必须用同一个数（NVDA-1221：正文 4.99%，估值 4.25%）。"""
    seen = [f for (k, _p), fs in (ledger._facts.items() if ledger is not None else ()) if k == key      # noqa: SLF001
            for f in fs if f.as_of <= as_of]
    if not seen:
        return None
    f = max(seen, key=lambda x: x.period)
    if max_age is not None and (as_of - date.fromisoformat(f.period)).days > max_age:
        return None
    return dict(value=float(f.value), date=f.period, source=source)


def ledger_shares(ledger, as_of: date) -> float | None:
    """账本里分析时点当日或之前最近一次报价推出的总股本（亿股）：市值 ÷ 现价，与研报正文的市值同一口径。"""
    caps = {f.period: f for (k, _p), fs in (ledger._facts.items() if ledger is not None else ()) if k == "market_cap"   # noqa: SLF001
            for f in fs if f.as_of <= as_of}
    if not caps:
        return None
    cap = caps[max(caps)]
    try:
        px = ledger.get("last_price", cap.period, as_of=as_of).value
    except (KeyError, LookAheadError):
        return None
    return float(cap.value / px) / 1e8 if px else None


def prompt_warnings(warnings: list[str], alerts: list[str]) -> list[str]:
    """进估值摘要（给撰写者看）的警告：折现率告警带阿拉伯数字，照抄会被裸数字检查驳回；那件事由 `rate_prompt` 说。"""
    return [x for x in warnings if x not in alerts]


def rate_alerts(cal: dict, ledger, as_of: date, us: bool) -> tuple[list[str], list[str]]:
    """校准结果 → (告警, 说明)。旧的校准结果没有来源记录时都为空。"""
    from ir_agent import rate_inputs as RI
    items = (cal.get("meta") or {}).get("rate_inputs") or []
    # 不限新旧：过旧的那条不会注入引擎，但研报正文照样引用它 —— 分叉正是这样来的
    led = ledger_rate(ledger, RATE_KEY[us][0], as_of, "", max_age=None) if items else None
    odd = RI.mismatch(items, led["value"] if led else None)
    return RI.alerts(items) + ([odd] if odd else []), RI.infos(items)


def _calibrate_us(D, C, code: str, as_of: date, ledger, years: int, us_ctx: dict):
    """美股校准：同一份 companyfacts 快照（按分析时点过滤）+ ir-agent 供给的行情，交给 us-dcf。

    返回 (cal, notes, stmts)。stmts 不为 None —— 账本与估值层同源，不需要事后 cross_check；
    两层选标签规则不同带来的差异由 `dcf_data_us.reconcile` 逐年对账、写进 notes。
    """
    from ir_agent import dcf_data_us as M

    # 一切取数失败都转成 DcfUnavailable：调用方（第一阶段的判断项校准、第二阶段的锚定计算）
    # 只接这一种 —— Tiingo / FRED / 快照的异常原样外抛会让整段崩掉（审查发现）
    try:
        store = us_ctx["store"]
        doc = store.load(us_ctx["companyfacts_sid"]).payload
        sub = store.load(us_ctx["submissions_sid"]).payload
    except Exception as e:                                   # noqa: BLE001
        raise DcfUnavailable(f"{code} 估值供数不可用：缺 companyfacts / submissions 快照"
                             f"（{e.__class__.__name__}: {e}）") from e
    shares = next((f for f in sorted((f for (k, _p), fs in ledger._facts.items()      # noqa: SLF001
                                      if k == "shares_outstanding" for f in fs if f.as_of <= as_of),
                                     key=lambda f: f.as_of, reverse=True)), None)
    if shares is None:
        raise DcfUnavailable(f"{code} 账本没有在外股数（封面数），无法折算每股价值 —— "
                             "不另行直连 SEC 补取（那一份不按分析时点过滤，与分析层不同源）")
    try:
        mi = M.market_inputs(code, as_of, store, ledger)
        # 业绩 8-K 已发、10-Q 未申报的那一季（#2b，2026-12-02）：读第一阶段落的 EX-99.1 快照，
        # 交给 us-dcf 自检后并入首年锚定。读不到就不传（照旧只用 10-Q），不另行联网。
        pr_kw = {}
        if us_ctx.get("pending_8k_sid"):
            try:
                html = store.load(us_ctx["pending_8k_sid"]).payload
                if isinstance(html, str) and html:
                    pr_kw["press_release_html"] = html
            except Exception:                                # noqa: BLE001
                pass
        # 美股首年锚定打开（用户 2026-11-17，推翻 2026-10-27 的关闭决定）：首年已有 10-Q 就用
        # 已公布季度实际 + 其余季度按去年同季 × (1 + 最近一季同比，逐季打折) 外推，与 A 股同一规则；门③ 的首年
        # 判断项同样取锚定值（spec 2026-11-17-year1-anchor）。
        cal = C.calibrate(code, years, anchor=True, meta=_us_meta(code, sub), facts=M.pit_us_gaap(doc, as_of),
                          shares=float(shares.value) / 1e6, splits=mi["splits"],
                          quote=mi["quote"], px=mi["px"], mkt=mi["mkt"], as_of=as_of,
                          rf=ledger_rate(ledger, RATE_KEY[True][0], as_of, RATE_KEY[True][1]),
                          spread_lookup=M.spread_lookup(as_of, store),
                          geo=M.geo_members(sub, us_ctx["fye"], store, as_of), **pr_kw)
        if isinstance(cal.get("meta"), dict):
            cal["meta"]["beta_src"] = mi.get("px_src", "")
    except DcfUnavailable:
        raise
    except Exception as e:                                   # noqa: BLE001
        raise DcfUnavailable(f"{code} 无法建模：{e.__class__.__name__}: {e}") from e
    _refuse_bad_inputs(code, cal)
    # us-dcf 的抽取诊断（换源 / 缺失 / 跨标签补缺 / 推导）交出来：XBRL 不单列营业成本时它会
    # 从 FMP 补数，那部分既不同源也不受分析时点约束，不能再写「同源」（审查发现）
    diag = (cal.get("meta") or {}).get("diag") or {}
    swapped = [str(x) for x in diag.get("换源") or []]
    head = ("报表由同一份 companyfacts 快照供数（按分析时点过滤，与分析层同源）" if not swapped else
            "报表由同一份 companyfacts 快照供数（按分析时点过滤），但部分科目不同源：" + "；".join(swapped))
    notes = [head + f"；行情：现价取账本，日线与拆股取 {mi.get('px_src') or 'Tiingo'}，标普 500 取 FRED"]
    notes += [f"引擎诊断「{k}」：" + "；".join(str(x) for x in v[:6]) + ("…" if len(v) > 6 else "")
              for k, v in diag.items() if k not in ("拆股", "换源") and v]
    notes += [x for x in [_rho_note(cal)] if x]
    notes += ["⚠ " + w for w in M.reconcile(cal["stmts"] | {"ends": cal["periods"]["annual"]},
                                             ledger, as_of, us_ctx["fye"])]
    return cal, notes, cal["stmts"]


def _refuse_bad_inputs(code: str, cal: dict) -> None:
    """输入有疑点就拒绝出每股价值。校准在填假设之前，所以人不会先签完再发现。"""
    if cal.get("input_problems"):
        raise DcfUnavailable(f"{code} 的报表输入有疑点，不出每股价值：" + "；".join(cal["input_problems"]))


def _rho_note(cal: dict) -> str:
    n = cal.get("_rho_n")
    if n is None or n >= 5 or cal.get("_rho"):
        return ""
    return f"蒙特卡洛里营收增速与毛利率的相关系数用 0：历史只有 {n} 个年度观测，不足五个，估不准"


def _price_notes(meta: dict) -> tuple[list[str], list[str]]:
    """行情源与 β 来源进 notes；β 退到不复权价格（取价备用的最后一档，带 ⚠）时另进 warnings 交审核
    （2026-12-08 格力：新浪日线间歇不可用，取价加了腾讯备用）。"""
    src = meta.get("beta_src") or ""
    note = (f"行情源 {meta.get('quote_source')}　β {meta.get('beta')}"
            f"（原始 {meta.get('beta_raw')}，{meta.get('beta_n')} 期）" + (f"；β 行情 {src}" if src else ""))
    return [note], ([f"β 用不复权价格回归（除权除息日的跳空未剔除）：{src}"] if "⚠" in src else [])


def _asof_note(as_of: date, meta: dict | None = None) -> list[str]:
    """as_of 与今天不一致时必须说出来 —— 否则就是个不报错的未来函数。

    校准已按分析时点取行情、β、无风险利率（meta.asof == as_of，2026-11-17 起）时不再提示 ——
    否则撰写者会把一句已不成立的话写进研报风险一节。"""
    today = date.today()
    if as_of >= today or (meta or {}).get("asof") == as_of.isoformat():
        # 美股回看较早的时点：国别溢价表不提供历史版本，取的仍是最新一期（地区收入已按申报日取）
        old = (today - as_of).days > 31 and any(x["name"].startswith("股权风险溢价") and "Damodaran" in x["source"]
                                               for x in (meta or {}).get("rate_inputs") or [])
        return ["国别风险溢价表取的是最新一期，不是分析时点当时的版本"] if old else []
    gap = (today - as_of).days
    return [f"本模型取的是**今日（{today}）**的行情与最新报表，"
            f"而本报告的分析时点是 {as_of}（相差 {gap} 天）。"
            f"估值口径因此比正文更新，两者不是同一时点上的判断。"]


def _stmt_value(D, stmts: dict, table: str, items, period: str):
    """按候选科目名逐个试。**返回值已是亿元** —— ashare_data.val() 读出
    原始值后除以 1e8，这一点必须与账本的元对齐，换算错了要么把每一项都
    报成天文数字的差异，要么把真实差异淹掉。
    """
    df = stmts.get(table)
    if df is None:
        return None
    for name in items:
        v = D.val(df, name, period)
        if v is not None:
            return v, name
    return None


def cross_check(cal: dict, ledger: FactLedger, as_of: date,
                D=None) -> list[str]:
    """把 ashare-dcf 取到的报表数与账本逐项对一遍。

    对不上不代表哪一边错了 —— 可能是口径差异（合并范围、追溯调整），
    但**必须报出来**: 研报正文写一个数、估值模型用另一个数而无人知晓，
    是这套系统最不该出现的事。
    """
    out: list[str] = []
    last = (cal.get("meta") or {}).get("last_annual")
    stmts = cal.get("stmts") or {}
    if not last:
        return ["ashare-dcf 未给出最近年报期间，无法交叉核对"]
    period = f"{last[:4]}FY"
    if D is None:
        D = _load(Path(os.environ.get(ENV_DIR) or DEFAULT_DIR))[0]

    for key, table, items in XCHECK_ITEMS:
        got = _stmt_value(D, stmts, table, items, last)
        if got is None:
            continue
        theirs, item = got
        try:
            ours = ledger.get(key, period, as_of=as_of).value / YI
        except (KeyError, LookAheadError):
            continue
        theirs = Decimal(str(theirs))
        if ours == 0:
            continue
        diff = abs(theirs - ours) / abs(ours)
        if diff > XCHECK_TOL:
            out.append(f"{item}@{period} 账本 {ours:.2f} 亿 vs 模型 "
                       f"{theirs:.2f} 亿（差 {diff:.1%}）")
    return out


def to_facts(res: DcfResult, as_of: date,
             source_id: str = "ashare_dcf") -> list[Fact]:
    """估值结果落账本，正文才能用占位符引用它。

    method=COMPUTED 而非 ESTIMATED: 这些数字是模型在给定假设下算出来的，
    确定性可复算（工作簿就在那里，公式引擎跑过）。**假设本身是判断，
    但由假设到结果这一步不是估计。**
    """
    def f(key: str, value: Decimal, unit: str) -> Fact:
        return Fact(key=key, value=value, unit=unit, period=as_of.isoformat(),
                    as_of=as_of, source_id=source_id, method=Method.COMPUTED)

    money = money_unit(res.code)
    out = [
        f("valuation.value_per_share", res.value_per_share, money),
        f("valuation.price", res.price, money),
        f("valuation.wacc", res.wacc, "ratio"),
        f("valuation.terminal_roic", res.terminal_roic, "ratio"),
        f("valuation.reinvest_rate", res.reinvest_rate, "ratio"),
        f("valuation.terminal_share", res.terminal_share, "ratio"),
        # 模型实际用于 WACC 的 β。账本里原本只有 ir-agent 自己回归的 `beta`
        # （对沪深300周频两年），研报想谈 WACC 只引得到那一个，于是把 WACC
        # 归因到了一个根本没参与计算的数上。
        f("valuation.beta", res.beta, "x"),
    ]
    out += [f(f"valuation.dcf_{k}", res.scenario_ps[k], money)
            for k in ("bear", "base", "bull") if k in res.scenario_ps]
    out += [f(f"valuation.dcf_stress_{k}", res.stress_ps[k], money) for k in ("bear", "bull") if k in res.stress_ps]
    if res.spread and "bear" in res.scenario_ps:
        for w, tag in (("0", "corr0"), ("0.6", "corr6")):          # 同组相关系数是假设，另给两个取值下的数
            out += [f(f"valuation.dcf_{k}_{tag}", Decimal(str(round(res.spread["alt"][w][k], 6))), money)
                    for k in ("bear", "bull")]
    if res.value_per_share_sbc_addback is not None:
        out.append(f("valuation.value_per_share_sbc_addback", res.value_per_share_sbc_addback, money))
    if res.wacc_term is not None:
        out.append(f("valuation.wacc_term", res.wacc_term, "ratio"))
    if res.nonop_fin_net:
        out.append(f("valuation.nonop_fin_net", res.nonop_fin_net, "元"))
    for key, val, unit in (("rd_total", res.rd_total, "元"), ("rd_capitalized", res.rd_capitalized, "元"),
                           ("rd_cap_rate", res.rd_cap_rate, "ratio"), ("rd_life", res.rd_life, "年")):
        if val is not None:
            out.append(f(f"valuation.{key}", val, unit))
    # 蒙特卡洛：键都以 `valuation.` 开头 —— 辩论裁判的可引用清单按这个前缀收
    # （`full._catalog_periods` 的 PROMPT_SIDE），换前缀就会被判成伪造、回写删光。
    m = res.mc
    if m:
        # 单位整体是「条路径」：摘要里占位符后不跟名词，模型就没处补空格
        #（生益科技试跑曾渲染成「50000 条 路径」）。
        out += [f("valuation.mc_paths", m["n"], "条路径"),
                f("valuation.mc_p5", m["p5"], money),
                f("valuation.mc_p50", m["p50"], money),
                f("valuation.mc_p95", m["p95"], money),
                f("valuation.mc_mean", m["mean"], money),
                f("valuation.mc_p_above", m["p_above"], "ratio")]
        out += [f(f"valuation.mc_swing_{i}", s, money)
                for i, (_, s) in enumerate(m.get("tornado") or [], 1)]
    return out


def _rd_fields(rc: dict) -> dict:
    """cal["rdcap"]（亿元）→ DcfResult 的研发投入三项（元 / 比例）。取不到的为 None。"""
    def yuan(x):
        return None if x is None else Decimal(str(round(float(x) * 1e8, 2)))
    rate = rc.get("rate")
    life = rc.get("life")
    return dict(rd_total=yuan(rc.get("total")), rd_capitalized=yuan(rc.get("capitalized")),
                rd_cap_rate=None if rate is None else Decimal(str(round(float(rate), 6))),
                rd_life=None if life is None else Decimal(int(life)),
                rd_complete=None if life is None else bool(rc.get("complete")))


def _mc_hist(cal: dict) -> dict:
    """蒙特卡洛的历史波动参数 —— 取法照抄 ashare_dcf.py 的 --mc 分支，不另发明一套。"""
    j = cal["judg"]
    return dict(sd_growth=j["g_stats"][1], sd_margin=j["gm_stats"][1],
                rho=cal.get("_rho", 0.0), rho_n=cal.get("_rho_n", 0),
                tax_mean=cal["gen"]["tax"], beta_mean=cal["dcf"]["beta"])


def _mc_skipped(e: Exception) -> str:
    return (f"蒙特卡洛未生成（{e.__class__.__name__}: {str(e)[:120]}）—— 工作簿没有"
            "蒙特卡洛页，研报第 8 节不得引用模拟结果")


def _monte_carlo(MC, path: str, cal: dict) -> tuple[dict, list[str]]:
    """追加「8_蒙特卡洛」页并取回分布摘要。返回 (结果, 告警)，失败时结果为空。

    **ashare-dcf 命令行一直有这一步，ir-agent 接入时漏了。** dcf.py 的模块说明
    把蒙特卡洛列为选用 ashare-dcf 的理由之一，`run()` 却只照抄了建表、验算、
    健全性三步 —— 生益科技 600183 的工作簿 8 张表，没有蒙特卡洛页。

    **它是附加层，失败不拖垮点估值，但不能静默。** 引擎自检（关掉随机后必须
    复现确定性模型）不过、或依赖缺失时，点估值照常交付，告警写明没有模拟结果，
    第 8 节才不会去编一个。缺历史波动时同样不跑：退回模板默认 σ 跑出来的
    P5/P95 读起来像结论，实际是模板参数。
    """
    try:
        out = MC.run(path, hist=_mc_hist(cal), quiet=True)
    except Exception as e:                                  # noqa: BLE001
        return {}, [_mc_skipped(e)]

    def d(x) -> Decimal:
        return Decimal(str(x))

    # 摆幅取一半，与命令行打印的「±」一致
    return {"n": Decimal(out["n"]), "p5": d(out["p5"]), "p50": d(out["p50"]),
            "p95": d(out["p95"]), "mean": d(out["mean"]),
            "p_above": d(out["p_above"]),
            "tornado": [(t["name"], d(t["swing"] / 2))
                        for t in (out.get("tornado") or [])[:3]]}, []


def _fin_notes(annual_url: str, notes: list[str]) -> dict | None:
    """最近年报附注里的两张表（一年内到期非流动资产明细、受限资产），交给 A 股校准判定非经营性金融资产
    （spec 2026-11-20-nonop-financial-assets）。读不到不阻断：返回 None，一年内到期部分按经营性、受限资金不扣，
    并在 notes 里写明。年报 PDF 与第①步共用缓存目录 snapshots/pdf。"""
    from ir_agent.sources import annual_notes as AN
    from ir_agent.sources.annual_pdf import _download
    try:
        n = AN.extract_fin_notes_from_pdf(_download(annual_url, Path("snapshots") / "pdf"))
    except Exception as e:                                  # noqa: BLE001
        notes.append(f"年报附注读取失败（{e.__class__.__name__}）—— 一年内到期的非流动资产按经营性处理、"
                     "受限资金不扣（保守）")
        return None
    notes += [f"年报附注：{m}（相应口径按保守处理）" for m in n.missing]
    if n.rd_note:
        notes.append(n.rd_note)
    return {"nca1y_fin": n.nca1y_fin, "statutory_reserve": n.statutory_reserve,
            "term_restricted": dict(n.term_restricted), "encumbered": dict(n.encumbered),
            # 研发投入表（spec 2026-11-24）：_calibrate 把这三项拆出去作 rd_disclosure，不进 fin_notes
            "rd_total": n.rd_total, "rd_capitalized": n.rd_capitalized, "rd_cap_ratio": n.rd_cap_ratio}


def _calibrate(D, C, code: str, as_of: date, ledger, years: int, annual_url: str = "",
               industry: str = ""):
    """取数 + 校准，不建模。返回 (cal, notes)。

    第一阶段只需要它: 校准值是 AI 填判断项的参照（历史均值、标准差、
    区间），而建模要等人工核实之后。
    """
    notes: list[str] = []
    stmts = None
    if ledger is not None:
        from ir_agent import dcf_data
        try:
            stmts = dcf_data.to_frames(ledger, as_of)
            cov = dcf_data.coverage(stmts)
            notes.append("报表由事实账本供数（已过双源交叉验证、带披露日）："
                         + "、".join(f"{t} {a}/{b} 项" for t, (a, b)
                                     in cov.items()))
        except dcf_data.MappingIncomplete as e:
            notes.append(f"⚠ 账本铺不出报表（{e}），已退回 DCF 自行取数 —— "
                         "此时分析层与估值层用的不是同一套数字")
    try:
        code = D.validate_code(code)
        fin_notes = _fin_notes(annual_url, notes) if annual_url else None
        kw = {"fin_notes": fin_notes} if fin_notes is not None else {}
        # 研发资本化（spec 2026-11-24）：摊销年限按申万行业；资本化率取年报「研发投入」表
        # 只在确有行业路径 / 确读到研发投入表时才传（缺省时 calibrate 取 5 年、资本化率未取到，与旧调用一致）
        from ir_agent.rd_life import life_for_sw
        if industry:
            kw["rd_life"] = life_for_sw(industry)
        if fin_notes is not None:
            disc = {"total": fin_notes.pop("rd_total", None), "capitalized": fin_notes.pop("rd_capitalized", None),
                    "rate": fin_notes.pop("rd_cap_ratio", None)}
            if any(v is not None for v in disc.values()):
                kw["rd_disclosure"] = disc
        if (rf := ledger_rate(ledger, RATE_KEY[False][0], as_of, RATE_KEY[False][1])) is not None:
            kw["rf"] = rf
        if as_of < date.today() and (sh := ledger_shares(ledger, as_of)):
            kw["shares"] = sh
        cal = C.calibrate(code, years, stmts=stmts, as_of=as_of, **kw)
    except getattr(D, "DataError", Exception) as e:
        raise DcfUnavailable(f"{code} 无法建模：{e}") from e
    notes += list((cal.get("rdcap") or {}).get("notes") or [])     # 缺科目、研发历史不足（终审 I3）
    fb = cal.get("fin_bridge") or {}
    if fb.get("items") and fb.get("kind") == "restricted_only":
        # 只有受限资金扣除（终审 I3）：不是财务公司，不能说「加回」
        notes.append(f"受限资金（质押、冻结、保证金等，年报附注）{-fb['net']:.2f} 亿已从净现金中扣除")
    elif fb.get("items"):
        notes.append(f"非经营性金融资产（财务公司等）净额 {fb['net']:.2f} 亿已按账面在股权桥加回（并入交易性金融资产，"
                     "不随营收增长、不进营运资本）：" + "；".join(f"{l} {v:.2f}" for l, v, _ in fb["items"])
                     + (f"；营收口径剔除财务公司利息等收入 {fb['rev_adj']:.2f} 亿" if fb.get("rev_adj") else ""))
    return cal, notes, stmts


def horizon(assumptions) -> int:
    """预测期年数。看判断项里存的护城河判断（填写时从战略稿读来，与判断项一起签过名）。目前只用于美股。"""
    from ir_agent import moat_evidence as ME
    wide = ME.width((getattr(assumptions, "moat", None) or {}).get("moats") or []) == "宽"
    return HORIZON_WIDE if wide and getattr(assumptions, "market", "") == "us" else HORIZON


def calibrate_only(code: str, *, as_of: date, ledger=None, years: int = HORIZON,
                   dirpath: Path | None = None, us_ctx: dict | None = None, annual_url: str = "",
                   industry: str = "") -> dict:
    """只校准不建模 —— 第一阶段用它拿到历史参照与预测期标签。"""
    from ir_agent.market import is_us

    D, C, _, _ = _load_for(code, dirpath)
    if is_us(code):
        return _calibrate_us(D, C, code, as_of, ledger, years, us_ctx or {})[0]
    return _calibrate(D, C, code, as_of, ledger, years, annual_url, industry)[0]


_SCEN_CN = {"bull": "乐观", "base": "中性", "bear": "悲观"}


def _close(a: list[float], b: list[float], tol: float) -> bool:
    return len(a) == len(b) and all(abs(x - y) <= tol for x, y in zip(a, b))


def anchored_year1(*, fy_rev: float, fy_cogs: float,
                   base_rev: float) -> tuple[float, float]:
    """首年锚定：由季度估算的全年营收与营业成本，算出首个预测年的 (营收增速, 毛利率)。

    全年营收 / 营业成本的估算规则（已公布季度用实际，其余季度按最近一季同比逐季打折外推，
    营收与成本各用各的同比，三档相同）只在 `ashare_calibrate.anchor_quarterly`
    定义一份；`1_假设` 第三小节用活公式实现，`ashare_verify.read_inputs` 独立重算。
    这里只做最后一步换算。

    **只能有这一份。** 回读校验、研报附录、第一阶段批准清单横幅都要说
    「首年实际用的是多少」，三处各算一遍，早晚算出三个不同的数。
    """
    return fy_rev / base_rev - 1, 1 - fy_cogs / fy_rev


def _effective_first_year(inp: dict) -> tuple[float, float] | None:
    """锚定开启时，首年**实际生效**的 (营收增速, 毛利率)。None = 没锚定。

    `1_假设` 的生效值 E 列在锚定开关 = 1 时取第三小节的「→ 隐含全年营业总收入 /
    营业成本」，完全不看情景列——也就是完全不看人批准的那个数。`read_inputs`
    的 `it` 字典里有独立重算的全年估算（`fy_rev` / `fy_cogs`），这里换算出来，
    好把"实际用的"与"人批准的"摆在一起给人看。
    """
    it = inp.get("it")
    if not it or not float(it.get("sw") or 0):
        return None
    fy_rev = float(it.get("fy_rev") or 0)
    o = inp.get("o") or {}
    base_rev = float(o.get("基期营业总收入") or o.get("基期营业收入") or 0)    # A 股 / us-dcf 的键名
    if not fy_rev or it.get("fy_cogs") is None or not base_rev:
        return None
    return anchored_year1(fy_rev=fy_rev, fy_cogs=float(it["fy_cogs"]), base_rev=base_rev)


# #2c（2026-12-02）：锚定后的全年毛利率落在「本年已公布季度 ∪ 去年未公布那几季」毛利率范围之外
# （两端各放宽 0.5pp）就标疑点，只标注不改数。只用已公布季度会误报季节性公司（德赛西威 Q4 低）。
ANCHOR_RANGE_TOL = 0.005


def anchor_range_doubt(anchor: dict | None) -> str:
    """锚定毛利率越界的疑点；不越界、缺季度数据或没有锚定时返回空串。"""
    if not anchor:
        return ""
    k = int(anchor.get("k") or 0)
    pr, pc = anchor.get("q_prev_rev") or [], anchor.get("q_prev_cogs") or []
    cr, cc = anchor.get("q_cur_rev") or [], anchor.get("q_cur_cogs") or []
    if not (1 <= k <= 3 and len(cr) >= k and len(cc) >= k and len(pr) == 4 and len(pc) == 4):
        return ""
    try:
        gms = [1 - cc[j] / cr[j] for j in range(k)] + [1 - pc[j] / pr[j] for j in range(k, 4)]
        gm = 1 - float(anchor["fy_cogs"]) / float(anchor["fy_rev"])
    except (TypeError, ZeroDivisionError, KeyError):
        return ""
    lo, hi = min(gms), max(gms)
    if lo - ANCHOR_RANGE_TOL <= gm <= hi + ANCHOR_RANGE_TOL:
        return ""
    cur = "Q1" + (f"–Q{k}" if k > 1 else "")
    prev = f"Q{k + 1}" + ("–Q4" if k < 3 else "")
    return (f"首年锚定毛利率 {gm:.2%} 超出已公布与可比季度的范围 {lo:.2%}–{hi:.2%}"
            f"（本年已公布 {cur}，去年 {prev}），请核对锚定外推是否被个别季度带偏")


def anchor_report_bits(cal: dict) -> tuple[str, str]:
    """研报与终端用的 (锚定规则说明, 越界疑点)；没有锚定时两者都是空串。"""
    from ir_agent import assume

    anchor = assume.anchor_from_cal(cal)
    if anchor is None:
        return "", ""
    return assume.anchor_rule_text(anchor), anchor_range_doubt(anchor)


def _anchor_note(judg: dict, inp: dict, rule: str = "") -> str:
    """首年被锚定覆盖时，把「人批准的」与「实际用的」并排写出来。没锚定、
    或两者恰好一致时返回空串。

    从 `_readback_check` 抽出来单独成一个出口：终端只是三处之一，研报
    附录也要说同一句话（研报正文一直按批准值讲首年）。说法沿用 cd142a1
    的取舍——**不说「不可采信」**：锚定用的是已披露中报的真实营收与成本，
    比一个判断可靠，说成错误会诱使人去关掉锚定。
    """
    eff = _effective_first_year(inp)
    if eff is None:
        return ""
    g_eff, m_eff = eff
    pairs = [("营收增速", float((judg.get("growth") or [0])[0]), g_eff),
             ("毛利率", float((judg.get("gm") or [0])[0]), m_eff)]
    diff = [f"{cn} 批准 {app:.2%} → 实际用 {act:.2%}"
            for cn, app, act in pairs if abs(app - act) > 5e-5]
    if not diff:
        return ""
    return (f"首年被「锚定」覆盖（{rule or '已公布季度用实际，其余季度按最近一季同比外推'}），"
            "人批准的值未参与建模："
            + "；".join(diff)
            + "。锚定以已披露的季度实际为主，通常比判断可靠，因此不算错"
              "——但待核实清单、终端与研报都是按批准值讲的，这个差异必须让人看见")


_OPEX_KEY = {"研发费用率": "rd", "销售及管理费用率": "sga", "销售费用率": "sell", "管理费用率": "admin",
             "其他经营费用率": "oth", "资本开支率": "capex", "有效税率": "tax"}


def _readback_opex(judg: dict, inp: dict, tol: float) -> list[str]:
    """费用率与稳态值也要回读（终审 I5）：建表时键名对不上会悄悄退回校准值，验算器读的是工作簿，发现不了。"""
    out: list[str] = []
    J = inp.get("judged") or {}

    def judge(cn, got, scen):
        if _close(got, [float(x) for x in scen.get("base") or []], tol):
            return
        hit = next((n for n, v in scen.items() if _close(got, [float(x) for x in v], tol)), "")
        out.append(f"工作簿的{cn}用的是{_SCEN_CN.get(hit, hit)}档，不是批准清单定案的中性档" if hit else
                   f"工作簿的{cn}与人工批准的对不上：工作簿 {got} —— 人批准的数没有进到真正参与估值的地方，"
                   "**本结果不可采信**")
    for item, scen in (judg.get("opex_scen") or {}).items():
        k = _OPEX_KEY.get(item)
        if k and k in J:
            want = scen.get("base") or []
            judge(item, [float(x) for x in J[k]][:len(want)], scen)
    st = inp.get("steady") or {}
    for item, scen in (judg.get("steady") or {}).items():
        k = "gm" if item == "稳态毛利率" else _OPEX_KEY.get(item.replace("稳态", "", 1))
        if k and k in st:
            judge(item, [float(st[k])], {c: [v] for c, v in scen.items()})
    return out


def _readback_check(judg: dict, inp: dict, tol: float = 1e-9, code: str = "", rule: str = "") -> list[str]:
    """建完表再回读一遍：工作簿里真正参与估值的数，是不是人批准的那几个。

    **闸门查的都是「用得对不对」，没有一道查「结果对不对」。** 人工批准
    判断项是整个流程的核心关卡，而批准之后一直没有任何一道检查回头确认
    这件事。踩过的两次（C2 / C-a）都是这条链断在中间：同一因子同一年
    两行，清单显示一行、工作簿用另一行；重复行让 path() 按年份排序后
    整体错位一格，人批准第 2 年的 7%、工作簿拿到第 1 年那条重复行的
    30%。两次都是人自己读工作簿才发现的，修法也都是"不许有重复行"
    ——仍然在查输入，没有查输出。

    `ashare_verify.read_inputs()` 本来就把工作簿里逐年的营收增速/毛利率
    读了回来（已并入「Δ」偏移），与 `assume.apply_to` 写进 `cal["judg"]`
    的三档比一遍即可闭环，成本几乎为零。

    对不上时分两种说法：数字命中了三档里的**另一档**（多半是工作簿的
    「选择情景」被改过），与数字**三档都对不上**（错位或没写进去）——
    前者是选错了档，后者是建模链断了，读者的处置完全不同。
    """
    problems: list[str] = []
    # **锚定会把首年整个换掉，而情景列看不出来。** 实测（生益科技
    # 600183）：人批准 2026 营收增速 22.31%、毛利率 27.77%，工作簿实际
    # 用的是 39.85% 与 30.69%——而下面那段比的是 `read_inputs` 的
    # growth/gm，那是 `path3()` 从 B/C/D **情景列**读的，情景列当然对得上
    # （`apply_to` 刚写进去的）。查了输入没查生效值，正是这道闸门本来要
    # 防的事，它自己犯了一遍。
    #
    # 锚定本身是对的：用已披露中报的真实营收与成本，比一个判断可靠。
    # 所以这条**不说"不可采信"**——说成错误会诱使人去关掉锚定，那才是
    # 坏事。要报的是"人批准的数没被用上"，让人知道自己批的是什么、
    # 模型跑的是什么。
    note = _anchor_note(judg, inp, rule)
    if note:
        problems.append(note)
    eff = _effective_first_year(inp)
    for key, cn, dkey in (("growth", "营收增速", "dg"), ("gm", "毛利率", "dm")):
        # 「Δ」是 1_假设 里人有意加的整体偏移，read_inputs 已经并进了
        # 逐年值。它不是错位，扣掉再比。
        delta = float(inp.get(dkey) or 0.0)
        want = [float(x) for x in (judg.get(key) or [])]
        # 只比判断期：工作簿第 6–10 年是过渡期公式，不是人批准的数（2026-11-16）
        got = [float(x) - delta for x in (inp.get(key) or [])][:len(want)]
        if eff is not None and got and want:
            # 锚定生效：首年参与估值的是第三小节的生效值，不是情景列（分解模式下情景列首年是
            # 因子原样合成，与锚定值差在 0.5pp 内）。首年「批准值 vs 生效值」只由上面的
            # _anchor_note 比（它不说不可采信）；这里只查第 2 年起（spec 2026-11-17）。
            got[0] = want[0]
        if _close(got, want, tol):
            continue
        scen = judg.get(f"{key}_scen") or {}
        hit = next((n for n, v in scen.items()
                    if _close(got, [float(x) for x in v], tol)), "")
        if hit:
            problems.append(
                f"工作簿的{cn}用的是{_SCEN_CN.get(hit, hit)}档，不是批准"
                f"清单定案的中性档——「选择情景」被改过，估值结果对应的"
                f"不是人批准的那一档")
        else:
            problems.append(
                f"工作簿的{cn}与人工批准的对不上：批准 {want}，工作簿 "
                f"{got} —— 人批准的数没有进到真正参与估值的地方，"
                f"**本结果不可采信**")
    return problems + _readback_opex(judg, inp, tol)


def _base_inputs(cal: dict, B, V) -> dict:
    """先建一份三档全部同向的临时工作簿，读出中性档输入，供收窄比例与参考项两处计算用。"""
    import copy
    import shutil
    import tempfile

    d = tempfile.mkdtemp(prefix="_base_")
    try:
        p = str(Path(d) / "w.xlsx")
        B.build(copy.deepcopy(cal), p)
        return V.read_inputs(p)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def run(code: str, out_dir: str | Path, *, as_of: date,
        ledger: FactLedger | None = None, years: int | None = None,
        dirpath: Path | None = None, assumptions=None,
        approved_by: str = "", us_ctx: dict | None = None, annual_url: str = "",
        industry: str = "") -> DcfResult:
    """跑一遍 ashare-dcf，返回结果与全部警告。

    **账本给定时由它供数**，DCF 不再自行取数 —— 分析层与估值层用同一套
    数字，不会悄悄分叉。账本的数已经过东财 × 新浪双源交叉验证、带披露日，
    比各取一套再事后比对更彻底。

    **不吞掉任何警告。** ashare-dcf 自己会报健全性问题（终值占比过高、
    再投资率失真、科目被抽干等），那些是它最有价值的部分之一。
    """
    from ir_agent.market import is_us

    us = is_us(code)
    years = years or horizon(assumptions)
    D, C, B, V = _load_for(code, dirpath)
    cal, notes, stmts = (_calibrate_us(D, C, code, as_of, ledger, years, us_ctx or {}) if us
                         else _calibrate(D, C, code, as_of, ledger, years, annual_url, industry))

    sp_block: dict = {}
    sp_error = ""
    if assumptions is not None:
        from ir_agent import assume
        raw_cal = assume.with_days(cal, assumptions)
        cal = assume.apply_to(cal, assumptions)
        if assume.has_model(assumptions):
            # **只有方法论预研成功过才有分解式。** 预研失败退回两标量
            # 模式时 assumptions.decomps 是空列表，此时不建「1b_驱动
            # 分解」表 —— 工作簿形状与从前完全一致，不留一张空表。
            cal["judg"]["drivers"] = assume.to_driver_block(assumptions, cal)
            notes.append("工作簿含「1b_驱动分解」表，"
                         "改一个因子会带动整条估值链重算")
        notes.append(
            "营收增速、毛利率、费用率三档与稳态值由分析结论填入"
            + (f"，经 {approved_by} 核实" if approved_by else
               "，**未经人工核实**")
            + "；其余假设（周转天数、折旧率、税率、β、Kd）"
            "由历史财务数据校准。")
    else:
        # 模板默认三档同值。不说出来，读者会以为那是三个不同的情景。
        notes.append("⚠ 判断项未填：营收增速与毛利率沿用模板默认值且"
                     "三档同值 —— 此时的「情景分析」只是把同一个数抄三遍")

    meta = cal["meta"]
    if approved_by and (bad := [x["name"] for x in meta.get("rate_inputs") or [] if x["status"] == "constant"]):
        # 设计 2026-12-26 第二节：写死的备用数不能进签过字的估值。多半是一时取数失败，重跑即可
        raise DcfUnavailable(f"折现率的{'、'.join(bad)}没有取到市场数据，只有写死的备用数，不能据此出已签核的估值；"
                             "请稍后重跑这一步")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    # 文件名不能含 % —— ashare_verify 会因此拒绝验算。
    name = str(meta.get("name") or code).replace("%", "")
    wb = out / f"{code}_{name}_DCF_{date.today():%Y%m%d}.xlsx"
    base_inp, rate_moved = None, ""
    if assumptions is not None:
        from ir_agent import rate_card, row_notes
        rate_moved = rate_card.drift(assumptions.rates, cal, assumptions.ke_adj)
        try:
            cal["judg"]["notes"] = row_notes.build(assumptions, cal, as_of, us)
        except Exception as e:                              # noqa: BLE001 —— 只是说明文字
            notes.append(f"假设页右侧的理由与对照没有写上（{e.__class__.__name__}: {str(e)[:80]}），不影响估值")
        from ir_agent import spread
        try:
            base_inp = _base_inputs(cal, B, V)
            sp_block = {**spread.compute(assumptions, raw_cal, base_inp, V, C), "borrowed": us}
        except Exception as e:                              # noqa: BLE001 —— 附加层，失败不拖垮点估值，但要写明
            sp_error = (f"悲观、乐观没有算出（{e.__class__.__name__}: {str(e)[:120]}）—— 只有中性值与压力情形"
                        "（所有判断项同时最差或最好），不要把压力情形当成悲观、乐观")
        else:
            cal["judg"]["spread"] = sp_block
    if base_inp is not None:
        from ir_agent import value_checks
        try:
            cal["judg"]["checks"] = value_checks.compute(assumptions, cal, base_inp, V, us)
        except Exception as e:                              # noqa: BLE001 —— 只展示的附加项
            notes.append(f"「现价要求什么」等参考项没有算出（{e.__class__.__name__}: {str(e)[:80]}），不影响估值")
    B.build(cal, str(wb))
    if sp_error:
        spread.relabel(wb)

    fails, dv = V.verify(str(wb))
    sc: dict = {}
    fails += [x[1:] for x in V.verify_all_scenarios(str(wb), quiet=True, values=sc)
              if x[0] != "Base"]
    ps3 = ({k.lower(): Decimal(str(v)) for k, v in sc.items()}
           if not fails and {"Bull", "Base", "Bear"} <= set(sc) else {})
    scenario_ps, stress_ps = {k: ps3[k] for k in ("bull", "base", "bear") if k in ps3}, {}
    if ps3 and sp_block:
        stress_ps = {"bear": ps3["stressbear"], "bull": ps3["stressbull"]}
    elif ps3 and sp_error:
        # 没算出收窄比例：工作簿里的三档是全部同向，只能叫压力情形，不能顶着悲观、乐观的名字交出去
        stress_ps, scenario_ps = {k: ps3[k] for k in ("bear", "bull")}, {"base": ps3["base"]}

    inp = V.read_inputs(str(wb))
    rows, _ = V.recompute(inp)
    # us-dcf 没有后两项检查（资产负债表与假设合理性的告警由它的 sanity 一并给出）
    warns = (V.sanity(dv, rows)
             + (V.balance_sheet_warnings(inp, rows) if hasattr(V, "balance_sheet_warnings") else [])
             + (V.assumption_warnings(inp) if hasattr(V, "assumption_warnings") else []))
    a_rule, a_doubt = anchor_report_bits(cal)          # 锚定规则说明与越界疑点（#2c）
    if assumptions is not None:
        # 见 `_readback_check`：人批准的数必须真的进了工作簿。**排在所有
        # 健全性告警前面** —— 数要是根本没进去，后面那些告警都是在给一个
        # 错的模型体检。
        warns = _readback_check(cal["judg"], inp, rule=a_rule) + list(warns)
    if rate_moved:
        warns = [rate_moved] + list(warns)
    if a_doubt:
        warns = [a_doubt] + list(warns)
    if dv.get("checks"):
        import checks_sheet

        from ir_agent import value_checks
        warns = list(warns) + value_checks.messages(dv["checks"], checks_sheet.show)
    if sp_error:
        warns = list(warns) + [sp_error]
    if sp_block.get("reversed"):
        warns = list(warns) + ["这些判断项往乐观走时每股价值反而下降：" + "、".join(sp_block["reversed"])
                               + "。公司亏损或回报低于资本成本时会这样；否则请核对填写方向或公式"]
    if assumptions is not None:
        import json

        from ir_agent import spread as SP
        (out / "scenario_spread.json").write_text(json.dumps(
            SP.to_json(sp_block, scenario_ps, stress_ps, money_unit(code), sp_error or ("" if ps3 else "公式引擎验算未通过")),
            ensure_ascii=False, indent=1), encoding="utf-8")

    # 与命令行 --mc 同一顺序：验算通过之后才追加「8_蒙特卡洛」页（见 `_monte_carlo`）。
    mc: dict = {}
    if not fails:
        try:
            MC = importlib.import_module("us_mc" if us else "ashare_mc")
        except ImportError as e:
            warns = list(warns) + [_mc_skipped(e)]
        else:
            mc, mc_warns = _monte_carlo(MC, str(wb), cal)
            warns = list(warns) + mc_warns
    else:
        warns = list(warns) + ["公式引擎验算未通过，蒙特卡洛未运行"]

    from ir_agent import rate_inputs as RI
    r_alerts, r_infos = rate_alerts(cal, ledger, as_of, us)
    from ir_agent import moat_evidence as ME
    ev0 = Decimal(str(dv["ev0"] if "ev0" in dv else dv["ev"]))         # us-dcf 叫 ev
    res = DcfResult(
        code=code, workbook=str(wb), years=years,
        price=Decimal(str(meta["price"])),
        value_per_share=Decimal(str(dv["ps"])),
        wacc=Decimal(str(dv["wacc"])),
        terminal_roic=Decimal(str(dv["roic"])),
        reinvest_rate=Decimal(str(dv["rr"])),
        terminal_share=(Decimal(str(dv["pvtv"])) / ev0 if ev0 else Decimal(0)),
        verified=not fails,
        as_of=as_of,
        anchor_note=(_anchor_note(cal["judg"], inp, a_rule) if assumptions is not None else ""),
        anchor_rule=a_rule,
        anchor_doubt=a_doubt,
        beta=Decimal(str(next(v for k, v in inp["dcf"].items() if k.startswith("Beta（5年")))),
        mc=mc,
        scenario_ps=scenario_ps, stress_ps=stress_ps, spread=(sp_block if ps3 else {}),
        moat_hint=ME.terminal_hint(dv) if getattr(assumptions, "moat", None) else "",
        value_per_share_sbc_addback=(_sbc_addback_ps(str(wb), V) if (us and not fails) else None),
        wacc_term=(Decimal(str(dv["wacc_term"])) if dv.get("wacc_term") is not None else None),
        nonop_fin_net=(Decimal(str(round((cal.get("fin_bridge") or {}).get("net", 0) * 1e8, 2)))
                       if (cal.get("fin_bridge") or {}).get("kind") == "finance" else None),
        **_rd_fields(cal.get("rdcap") or {}),
        rate_alerts=r_alerts, rate_infos=r_infos, rate_prompt=RI.prompt_line(meta.get("rate_inputs") or []),
        warnings=r_alerts + [str(w) for w in warns] + _price_notes(meta)[1],
        notes=notes + _asof_note(as_of, meta) + _price_notes(meta)[0]
        + [f"校准被截断：{x}" for x in (cal.get("clamps") or [])],
    )
    # 量级对账在前、验算失败在后 —— 插入顺序相反，于是验算失败最终排第一。
    # 公式引擎都没跑通是更根本的断言，该排在最前面。
    cap_rel = None
    if us:
        try:
            cap_rel = _cap_rel_diff(Decimal(str(inp["o"]["摊薄股数（百万股）"])), res.price, ledger, as_of)
        except (KeyError, ArithmeticError, ValueError):
            cap_rel = None
    res = _with_scale_check(res, cap_rel_diff=cap_rel)
    # 终值退化与量级错位同级（都是「不可采信」），排在验算失败之后 ——
    # 公式引擎都没跑通是更根本的断言。
    res.warnings = _terminal_warnings(res.terminal_share) + list(res.warnings)
    if not res.verified:
        res.warnings.insert(0, f"公式引擎验算失败 {len(fails)} 处，"
                               "本结果不可采信")
    if ledger is not None and stmts is None and not us:      # 美股两层同源，差异已由 reconcile 对账
        # 只在**退回自行取数**时才需要事后比对。账本供数时两边同源，
        # 比对必然一致，跑它只是浪费 —— 真正的验证在 dcf_data 的映射
        # 核验里（账本铺的表 vs 原生接口，逐格比对）。
        res.crosscheck = cross_check(cal, ledger, as_of, D)
    return res
