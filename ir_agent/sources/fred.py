"""美国宏观与利率：FRED / ALFRED。

**时点**：请求的版本窗口是 `[观测窗口起点, as_of]`（ALFRED），每个观测日期取 `realtime_end ==
as_of` 的那一版 —— 即 as_of 当天仍然有效的版本：GDP 初值，而不是三个月后的修订值。该版本的
`realtime_start` 就是它开始可见的日期，作为事实的 as_of。

注意 FRED 会把返回的 realtime_start / realtime_end **截到请求窗口内**：若窗口是
`[as_of, as_of]`，每条观测的生效日都会被截成 as_of，真实发布日就丢了（审查发现，此前即如此）。
A 股宏观只能按「统计期末 + 保守滞后」推算披露日，这里有真实的版本日期。

**指标**：ISM PMI、Conference Board 领先指数属付费数据，不用。领先 / 同步 / 滞后的归类按
CFA 三条定义（转折点先于 / 接近 / 晚于整体经济）套用到 FRED 可得指标，是本项目的映射。
A 股专有指标（PMI、M1/M2）美股路径不产出，周期打分按缺失维度跳过，阶段 2 再重配。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

import requests

from ir_agent.ledger import Fact, Method
from ir_agent.sources.macro import (COINCIDENT, LAGGING, LEADING, MacroSnapshot,
                                     MacroUnavailable)

URL = "https://api.stlouisfed.org/fred/series/observations"
TIMEOUT = 20
FX = "汇率"
HISTORY = timedelta(days=366 * 6)            # 取六年：够算同比与近几年趋势；日度约 1560 个版本，低于 FRED 单次两千个的上限


@dataclass(frozen=True)
class UsSeries:
    key: str
    series_id: str
    transform: str          # "yoy" 同比 | "level" 原值 | "pct" 百分数转小数
    freq: str               # "M" 月 | "Q" 季（单季）| "D" 日 / 周
    cls: str | None         # 领先 / 同步 / 滞后；利率不归类
    unit: str = "ratio"
    scale: Decimal = Decimal(1)


US_MACRO: tuple[UsSeries, ...] = (
    UsSeries("macro.cpi_yoy", "CPIAUCSL", "yoy", "M", LAGGING),
    UsSeries("macro.ppi_yoy", "PPIACO", "yoy", "M", COINCIDENT),
    UsSeries("macro.gdp_real_yoy", "GDPC1", "yoy", "Q", COINCIDENT),
    UsSeries("macro.gdp_nominal_yoy", "GDP", "yoy", "Q", COINCIDENT),
    # FRED 的 GDP 以十亿美元计（季调年化）
    UsSeries("macro.gdp_nominal", "GDP", "level", "Q", COINCIDENT, "美元", Decimal(10) ** 9),
    UsSeries("macro.unemployment", "UNRATE", "pct", "M", LAGGING),
    # 周期框架的利润与库存维度（A 股取不到）：企业税后利润（季度）、全行业库存销售比
    UsSeries("macro.corporate_profits_yoy", "CP", "yoy", "Q", COINCIDENT),
    UsSeries("macro.inventory_sales_ratio", "ISRATIO", "level", "M", LAGGING, "x"),
    UsSeries("macro.industrial_production_yoy", "INDPRO", "yoy", "M", COINCIDENT),
    UsSeries("macro.retail_sales_yoy", "RSAFS", "yoy", "M", COINCIDENT),
    UsSeries("macro.initial_claims", "ICSA", "level", "D", LEADING, "人"),
    UsSeries("macro.building_permits", "PERMIT", "level", "M", LEADING, "千套"),
    UsSeries("macro.consumer_sentiment", "UMCSENT", "level", "M", LEADING, "index"),
    # ISM PMI 付费、不用；地区联储的制造业调查免费且同为扩散指数（零为荣枯线），作先行指标替代。
    # OECD 美国综合领先指标在 FRED 上停更于 2024-01（2026-10-26 实测），不收。
    UsSeries("macro.philly_fed_mfg", "GACDFSA066MSFRBPHI", "level", "M", LEADING, "index"),
    UsSeries("macro.empire_state_mfg", "GACDISA066MSFRBNY", "level", "M", LEADING, "index"),
    # 美元汇率：境外收入占比高的公司（苹果过半）折算与定价都受它影响。ICE 的 DXY 是专有
    # 指数，FRED 上取美联储编制的广义美元指数（月均，可算同比）。不属于三分法，单列「汇率」组
    UsSeries("macro.usd_index", "TWEXBGSMTH", "level", "M", FX, "index"),
    UsSeries("macro.usd_index_yoy", "TWEXBGSMTH", "yoy", "M", FX),
    UsSeries("macro.term_spread", "T10Y2Y", "pct", "D", LEADING),
    UsSeries("macro.hy_spread", "BAMLH0A0HYM2", "pct", "D", LEADING),
    UsSeries("rate.ust_10y", "DGS10", "pct", "D", None),
    UsSeries("rate.ust_2y", "DGS2", "pct", "D", None),
)
US_INDICATOR_CLASS = {s.key: s.cls for s in US_MACRO if s.cls}

# FF49 行业 → 官方统计（人口普查局出货与零售、美联储分行业工业产出、劳工统计局就业与 PPI、经济分析局
# 消费与投资）。美股免费渠道没有卖方研报的行业测算；这些是政府口径的行业数，按当时版本入账，
# 键以 `macro.ind_` 开头 —— 与宏观同样挂在自己的月度（或单季）期间上，进事实目录的规则不必另写。
# 2026-12-04 扩到 49 个行业（spec 2026-12-04-industry-cycle-design §4.1）：每条都核实过仍在更新；
# 没有政府口径行业序列的写进 NO_INDUSTRY_STATS。
def _y(name: str, sid: str, freq: str = "M") -> UsSeries:
    return UsSeries(f"macro.ind_{name}_yoy", sid, "yoy", freq, None)


_IND = {
    # 现有四个行业的序列（键不变）
    "computer_shipments": _y("computer_shipments", "A34SVS"),
    "computer_production": _y("computer_production", "IPG334S"),
    "semiconductor_production": _y("semiconductor_production", "IPG3344S"),
    "machinery_shipments": _y("machinery_shipments", "A33SVS"),
    "machinery_production": _y("machinery_production", "IPG333S"),
    "retail_sales": _y("retail_sales", "RSXFS"),
    "general_merchandise_sales": _y("general_merchandise_sales", "RSGMS"),
    # 2026-12-04 新增
    "farm_ppi": _y("farm_ppi", "WPU01"),
    "food_shipments": _y("food_shipments", "A11SVS"),
    "food_production": _y("food_production", "IPG311S"),
    "food_ppi": _y("food_ppi", "PCU311311"),
    "beverage_tobacco_shipments": _y("beverage_tobacco_shipments", "A12SVS"),
    "beverage_production": _y("beverage_production", "IPG3121S"),
    "tobacco_production": _y("tobacco_production", "IPG3122S"),
    "hobby_retail": _y("hobby_retail", "RSSGHBMS"),
    "misc_mfg_production": _y("misc_mfg_production", "IPG339S"),
    "leisure_employment": _y("leisure_employment", "CES7071300001"),
    "recreation_pce": _y("recreation_pce", "DRCARC1Q027SBEA", "Q"),
    "printing_production": _y("printing_production", "IPG323S"),
    "paper_production": _y("paper_production", "IPG322S"),
    "toiletries_production": _y("toiletries_production", "IPG3256S"),
    "health_store_retail": _y("health_store_retail", "RSHPCS"),
    "apparel_production": _y("apparel_production", "IPG315A6S"),
    "apparel_retail": _y("apparel_retail", "RSCCAS"),
    "healthcare_employment": _y("healthcare_employment", "CES6562000001"),
    "health_services_pce": _y("health_services_pce", "DHLCRC1Q027SBEA", "Q"),
    "medical_equipment_production": _y("medical_equipment_production", "IPN3391S"),
    "pharma_production": _y("pharma_production", "IPG3254S"),
    "pharma_shipments": _y("pharma_shipments", "A25BVS"),
    "chemical_production": _y("chemical_production", "IPG325S"),
    "chemical_ppi": _y("chemical_ppi", "PCU325325"),
    "plastics_rubber_production": _y("plastics_rubber_production", "IPG326S"),
    "textile_production": _y("textile_production", "IPG313A4S"),
    "nonmetallic_mineral_production": _y("nonmetallic_mineral_production", "IPG327S"),
    "construction_spending": _y("construction_spending", "TTLCONS"),
    "housing_starts": _y("housing_starts", "HOUST"),
    "steel_production": _y("steel_production", "IPG3311A2S"),
    "primary_metals_shipments": _y("primary_metals_shipments", "A31SVS"),
    "steel_ppi": _y("steel_ppi", "WPU1017"),
    "fabricated_metal_production": _y("fabricated_metal_production", "IPG332S"),
    "electrical_shipments": _y("electrical_shipments", "A35SVS"),
    "electrical_production": _y("electrical_production", "IPG335S"),
    "auto_sales": _y("auto_sales", "TOTALSA"),
    "auto_production": _y("auto_production", "IPG3361T3S"),
    "auto_inventory_sales": UsSeries("macro.ind_auto_inventory_sales", "AISRSA", "level", "M", None, "x"),
    "civil_aircraft_orders": _y("civil_aircraft_orders", "ANAPNO"),
    "aerospace_production": _y("aerospace_production", "IPG3364S"),
    "other_transport_production": _y("other_transport_production", "IPG3365T9S"),
    "defense_aircraft_orders": _y("defense_aircraft_orders", "ADAPNO"),
    "defense_spending": _y("defense_spending", "FDEFX", "Q"),
    "metal_mining_production": _y("metal_mining_production", "IPG2122S"),
    "nonmetal_mining_production": _y("nonmetal_mining_production", "IPG2123S"),
    "coal_production": _y("coal_production", "IPN2121S"),
    "oil_gas_production": _y("oil_gas_production", "IPG211S"),
    # spec 写的是日度 DCOILWTICO；改用月均 MCOILWTICO（计划裁定）：日度同比按「去年同日」取，
    # 遇 2 月 29 日无对应日，且日度版本量大；月均与其他月度序列同一方向口径
    "wti_price": _y("wti_price", "MCOILWTICO"),
    "electric_power_production": _y("electric_power_production", "IPG2211S"),
    "gas_utility_production": _y("gas_utility_production", "IPG2212S"),
    "telecom_employment": _y("telecom_employment", "CES5051700001"),
    "personal_services_employment": _y("personal_services_employment", "CES8081200001"),
    "business_services_employment": _y("business_services_employment", "USPBS"),
    "software_investment": _y("software_investment", "B985RC1Q027SBEA", "Q"),
    "information_employment": _y("information_employment", "USINFO"),
    "instruments_shipments": _y("instruments_shipments", "A34KVS"),
    "instruments_production": _y("instruments_production", "IPG3345S"),
    "converted_paper_production": _y("converted_paper_production", "IPG3222S"),
    "freight_index": _y("freight_index", "TSIFRGHT"),
    "truck_tonnage": _y("truck_tonnage", "TRUCKD11"),
    "wholesale_sales": _y("wholesale_sales", "S42SMSM144SCEN"),
    "wholesale_inventory_sales": UsSeries("macro.ind_wholesale_inventory_sales", "R42IRSM163SCEN",
                                          "level", "M", None, "x"),
    "restaurant_sales": _y("restaurant_sales", "RSFSDP"),
    "business_loans": _y("business_loans", "BUSLOANS"),
    "loan_delinquency": UsSeries("macro.ind_loan_delinquency", "DRALACBS", "pct", "Q", None),
    "pc_insurance_ppi": _y("pc_insurance_ppi", "PCU524126524126"),
    # spec 写的是成屋销售 EXHOSLUSM495S：它不在 ALFRED 版本库（当时版本取回 HTTP 400）、只给最近
    # 14 期（2026-12-04 全量探测）。改用人口普查局新屋销售，按当时版本可取
    "new_home_sales": _y("new_home_sales", "HSN1F"),
    "home_prices": _y("home_prices", "CSUSHPINSA"),
}
D_, S_, P_, I_, C_ = "需求", "供给", "价格", "库存", "信用"
# 行业 → (序列, 端)。「端」按行业给：同一序列在不同行业里可能分属两端（新屋开工：建筑是需求、房地产是供给）
_ROWS: dict[int, tuple[tuple[str, str], ...]] = {
    1: (("farm_ppi", P_), ("food_shipments", D_)),
    2: (("food_shipments", D_), ("food_production", S_), ("food_ppi", P_)),
    3: (("beverage_tobacco_shipments", D_), ("beverage_production", S_)),
    4: (("beverage_production", S_), ("beverage_tobacco_shipments", D_)),
    5: (("tobacco_production", S_), ("beverage_tobacco_shipments", D_)),
    6: (("hobby_retail", D_), ("misc_mfg_production", S_)),
    7: (("leisure_employment", S_), ("recreation_pce", D_)),
    8: (("printing_production", S_), ("paper_production", S_)),
    9: (("toiletries_production", S_), ("health_store_retail", D_)),
    10: (("apparel_production", S_), ("apparel_retail", D_)),
    11: (("healthcare_employment", S_), ("health_services_pce", D_)),
    12: (("medical_equipment_production", S_), ("health_services_pce", D_)),
    13: (("pharma_production", S_), ("pharma_shipments", D_)),
    14: (("chemical_production", S_), ("chemical_ppi", P_)),
    15: (("plastics_rubber_production", S_),),
    16: (("textile_production", S_),),
    17: (("nonmetallic_mineral_production", S_), ("construction_spending", D_)),
    18: (("construction_spending", D_), ("housing_starts", D_)),
    19: (("steel_production", S_), ("primary_metals_shipments", D_), ("steel_ppi", P_)),
    20: (("fabricated_metal_production", S_),),
    21: (("machinery_shipments", D_), ("machinery_production", S_)),
    22: (("electrical_shipments", D_), ("electrical_production", S_)),
    23: (("auto_sales", D_), ("auto_production", S_), ("auto_inventory_sales", I_)),
    24: (("civil_aircraft_orders", D_), ("aerospace_production", S_)),
    25: (("other_transport_production", S_),),
    26: (("defense_aircraft_orders", D_), ("defense_spending", D_)),
    27: (("metal_mining_production", S_),),
    28: (("metal_mining_production", S_), ("nonmetal_mining_production", S_)),
    29: (("coal_production", S_),),
    30: (("oil_gas_production", S_), ("wti_price", P_)),
    31: (("electric_power_production", S_), ("gas_utility_production", S_)),
    32: (("telecom_employment", S_),),
    33: (("personal_services_employment", S_),),
    34: (("business_services_employment", S_),),
    35: (("computer_shipments", D_), ("computer_production", S_)),
    36: (("software_investment", D_), ("information_employment", S_)),
    37: (("semiconductor_production", S_), ("computer_shipments", D_)),
    38: (("instruments_shipments", D_), ("instruments_production", S_)),
    39: (("misc_mfg_production", S_),),
    40: (("converted_paper_production", S_),),
    41: (("freight_index", D_), ("truck_tonnage", D_)),
    42: (("wholesale_sales", D_), ("wholesale_inventory_sales", I_)),
    43: (("retail_sales", D_), ("general_merchandise_sales", D_)),
    44: (("restaurant_sales", D_),),
    45: (("business_loans", D_), ("loan_delinquency", C_)),
    46: (("pc_insurance_ppi", P_),),
    47: (("new_home_sales", D_), ("housing_starts", S_), ("home_prices", P_)),
}
US_INDUSTRY: dict[int, tuple[UsSeries, ...]] = {n: tuple(_IND[k] for k, _ in rows) for n, rows in _ROWS.items()}
NO_INDUSTRY_STATS: dict[int, str] = {
    48: "交易与资管活动没有政府口径的月度行业序列；利率、信用利差已在总量宏观里",
    49: "杂项行业，没有对应口径的政府行业序列",
}
IND_LABELS = {
    "macro.ind_computer_shipments_yoy": "计算机与电子产品制造商出货额同比（人口普查局）",
    "macro.ind_computer_production_yoy": "计算机与电子产品工业产出同比（美联储）",
    "macro.ind_semiconductor_production_yoy": "半导体及电子元件工业产出同比（美联储）",
    "macro.ind_machinery_shipments_yoy": "机械制造商出货额同比（人口普查局）",
    "macro.ind_machinery_production_yoy": "机械工业产出同比（美联储）",
    "macro.ind_retail_sales_yoy": "零售销售同比（人口普查局）",
    "macro.ind_general_merchandise_sales_yoy": "综合商品零售销售同比（人口普查局）",
    "macro.ind_farm_ppi_yoy": "农产品生产者价格指数同比（劳工统计局）",
    "macro.ind_food_shipments_yoy": "食品制造商出货额同比（人口普查局）",
    "macro.ind_food_production_yoy": "食品工业产出同比（美联储）",
    "macro.ind_food_ppi_yoy": "食品制造业生产者价格指数同比（劳工统计局）",
    "macro.ind_beverage_tobacco_shipments_yoy": "饮料与烟草制造商出货额同比（人口普查局）",
    "macro.ind_beverage_production_yoy": "饮料工业产出同比（美联储）",
    "macro.ind_tobacco_production_yoy": "烟草工业产出同比（美联储）",
    "macro.ind_hobby_retail_yoy": "体育用品、爱好、乐器与书店零售额同比（人口普查局）",
    "macro.ind_misc_mfg_production_yoy": "杂项制造工业产出同比（美联储）",
    "macro.ind_leisure_employment_yoy": "娱乐、博彩与休闲业就业人数同比（劳工统计局）",
    "macro.ind_recreation_pce_yoy": "个人消费支出：休闲娱乐服务同比（经济分析局，季度）",
    "macro.ind_printing_production_yoy": "印刷工业产出同比（美联储）",
    "macro.ind_paper_production_yoy": "造纸工业产出同比（美联储）",
    "macro.ind_toiletries_production_yoy": "肥皂、清洁剂与化妆品工业产出同比（美联储）",
    "macro.ind_health_store_retail_yoy": "保健与个人护理用品店零售额同比（人口普查局）",
    "macro.ind_apparel_production_yoy": "服装与皮革工业产出同比（美联储）",
    "macro.ind_apparel_retail_yoy": "服装与配饰店零售额同比（人口普查局）",
    "macro.ind_healthcare_employment_yoy": "医疗保健与社会救助就业人数同比（劳工统计局）",
    "macro.ind_health_services_pce_yoy": "个人消费支出：医疗服务同比（经济分析局，季度）",
    "macro.ind_medical_equipment_production_yoy": "医疗设备与用品工业产出同比（美联储）",
    "macro.ind_pharma_production_yoy": "医药工业产出同比（美联储）",
    "macro.ind_pharma_shipments_yoy": "医药制造商出货额同比（人口普查局）",
    "macro.ind_chemical_production_yoy": "化工工业产出同比（美联储）",
    "macro.ind_chemical_ppi_yoy": "化工制造业生产者价格指数同比（劳工统计局）",
    "macro.ind_plastics_rubber_production_yoy": "塑料与橡胶制品工业产出同比（美联储）",
    "macro.ind_textile_production_yoy": "纺织品工业产出同比（美联储）",
    "macro.ind_nonmetallic_mineral_production_yoy": "非金属矿物制品工业产出同比（美联储）",
    "macro.ind_construction_spending_yoy": "建筑支出总额同比（人口普查局）",
    "macro.ind_housing_starts_yoy": "新屋开工同比（人口普查局）",
    "macro.ind_steel_production_yoy": "钢铁制品工业产出同比（美联储）",
    "macro.ind_primary_metals_shipments_yoy": "初级金属制造商出货额同比（人口普查局）",
    "macro.ind_steel_ppi_yoy": "钢材生产者价格指数同比（劳工统计局）",
    "macro.ind_fabricated_metal_production_yoy": "金属制品工业产出同比（美联储）",
    "macro.ind_electrical_shipments_yoy": "电气设备、家电与元件制造商出货额同比（人口普查局）",
    "macro.ind_electrical_production_yoy": "电气设备、家电与元件工业产出同比（美联储）",
    "macro.ind_auto_sales_yoy": "汽车总销量同比（经济分析局，季调年化）",
    "macro.ind_auto_production_yoy": "汽车及零部件工业产出同比（美联储）",
    "macro.ind_auto_inventory_sales": "汽车库存销售比（经济分析局；上行表示库存积压）",
    "macro.ind_civil_aircraft_orders_yoy": "非国防飞机及零部件新订单同比（人口普查局）",
    "macro.ind_aerospace_production_yoy": "航空航天产品工业产出同比（美联储）",
    "macro.ind_other_transport_production_yoy": "铁路设备、船舶等其他运输设备工业产出同比（美联储）",
    "macro.ind_defense_aircraft_orders_yoy": "国防飞机及零部件新订单同比（人口普查局）",
    "macro.ind_defense_spending_yoy": "联邦国防消费支出与投资同比（经济分析局，季度）",
    "macro.ind_metal_mining_production_yoy": "金属矿采选工业产出同比（美联储）",
    "macro.ind_nonmetal_mining_production_yoy": "非金属矿采选工业产出同比（美联储）",
    "macro.ind_coal_production_yoy": "煤炭开采工业产出同比（美联储）",
    "macro.ind_oil_gas_production_yoy": "油气开采工业产出同比（美联储）",
    "macro.ind_wti_price_yoy": "WTI 原油月均价同比（能源信息署）",
    "macro.ind_electric_power_production_yoy": "电力工业产出同比（美联储）",
    "macro.ind_gas_utility_production_yoy": "天然气配送工业产出同比（美联储）",
    "macro.ind_telecom_employment_yoy": "电信业就业人数同比（劳工统计局）",
    "macro.ind_personal_services_employment_yoy": "个人与洗衣服务业就业人数同比（劳工统计局）",
    "macro.ind_business_services_employment_yoy": "专业与商业服务业就业人数同比（劳工统计局）",
    "macro.ind_software_investment_yoy": "私人软件固定投资同比（经济分析局，季度）",
    "macro.ind_information_employment_yoy": "信息业就业人数同比（劳工统计局）",
    "macro.ind_instruments_shipments_yoy": "电子医疗、测量与控制仪器制造商出货额同比（人口普查局）",
    "macro.ind_instruments_production_yoy": "导航、测量与控制仪器工业产出同比（美联储）",
    "macro.ind_converted_paper_production_yoy": "纸制品加工工业产出同比（美联储）",
    "macro.ind_freight_index_yoy": "货运服务指数同比（交通统计局）",
    "macro.ind_truck_tonnage_yoy": "卡车吨位指数同比（美国卡车协会，经交通统计局）",
    "macro.ind_wholesale_sales_yoy": "商业批发商销售额同比（人口普查局）",
    "macro.ind_wholesale_inventory_sales": "商业批发商库存销售比（人口普查局；上行表示库存积压）",
    "macro.ind_restaurant_sales_yoy": "餐饮场所零售额同比（人口普查局）",
    "macro.ind_business_loans_yoy": "商业银行工商业贷款同比（美联储）",
    "macro.ind_loan_delinquency": "商业银行全部贷款拖欠率（美联储，季度；上行表示信用恶化）",
    "macro.ind_pc_insurance_ppi_yoy": "财产与意外险直保公司生产者价格指数同比（劳工统计局，代表保费定价）",
    "macro.ind_new_home_sales_yoy": "新屋（独户）销售同比（人口普查局）",
    "macro.ind_home_prices_yoy": "全美房价指数同比（标普 Case-Shiller）",
}


def industry_series(ff49: int) -> tuple[UsSeries, ...]:
    return US_INDUSTRY.get(ff49, ())


def industry_rows(ff49: int) -> tuple[tuple[UsSeries, str], ...]:
    """(序列, 端)：端为 需求 / 供给 / 价格 / 库存 / 信用。"""
    return tuple((_IND[k], side) for k, side in _ROWS.get(ff49, ()))


def _all_specs() -> tuple[UsSeries, ...]:
    return US_MACRO + tuple(dict.fromkeys(s for v in US_INDUSTRY.values() for s in v))


def classify(key: str) -> str | None:
    return US_INDICATOR_CLASS.get(key)


def _key() -> str:
    k = os.environ.get("FRED_API_KEY", "").strip()
    if not k:
        raise MacroUnavailable("FRED 不可用：未设置 FRED_API_KEY")
    return k


def _period(d: date, freq: str) -> str:
    if freq == "M":
        return f"{d.year}-{d.month:02d}"
    if freq == "Q":
        return f"{d.year}Q{(d.month - 1) // 3 + 1}S"        # 单季，与累计口径的 Q1/H1 区分
    return d.isoformat()


def _realtime_end(as_of: date) -> str:
    """版本窗口的终点。分析时点是今天或昨天时取「当前有效版本」（9999-12-31）：FRED 按美国
    时间计日期，本机日期跑在前面时，realtime_end=今天 会被拒绝（HTTP 400，联网发现）。"""
    return "9999-12-31" if as_of >= date.today() - timedelta(days=1) else as_of.isoformat()


def _observations(series_id: str, as_of: date, store) -> tuple[list[dict], str]:
    start = (as_of - HISTORY).isoformat()
    # 版本窗口与观测窗口同起点：观测日期不早于该起点的数值不可能在起点之前公布，
    # 截断不改变任何返回观测的真实生效日；从 1776 年开窗则日度序列超出版本数上限。
    public = {"series_id": series_id, "file_type": "json",
              "realtime_start": start, "realtime_end": _realtime_end(as_of),
              "observation_start": start}
    try:
        r = requests.get(URL, params={**public, "api_key": _key()}, timeout=TIMEOUT)
    except requests.RequestException as e:       # 异常文本可能带 key，不透传
        raise MacroUnavailable(f"FRED {series_id} 网络错误 {e.__class__.__name__}") from None
    if r.status_code != 200:
        raise MacroUnavailable(f"FRED {series_id} HTTP {r.status_code}")
    body = r.json()
    sid = store.save(source=f"fred_{series_id.lower()}", payload=body, url=URL,
                     fetched_at=datetime.now(), params=public)
    return body.get("observations") or [], sid


def fetch_series_asof(series_id: str, as_of: date, store) -> list[Fact]:
    """一个 FRED 序列在 as_of 当时的版本 → 登记表里用到它的所有账本键。"""
    specs = [s for s in _all_specs() if s.series_id == series_id]
    if not specs:
        raise ValueError(f"{series_id} 不在美国宏观与行业登记表里")
    obs, sid = _observations(series_id, as_of, store)
    points: dict[date, tuple[Decimal, date]] = {}
    current = _realtime_end(as_of)
    for o in obs:
        if o.get("realtime_end") != current:
            continue                         # 已被后续修订取代的旧版本
        if o.get("value") in (None, "", "."):
            continue
        points[date.fromisoformat(o["date"])] = (Decimal(o["value"]),
                                                 date.fromisoformat(o["realtime_start"]))

    out = []
    for s in specs:
        for d, (v, seen) in sorted(points.items()):
            if s.transform == "yoy":
                prev = points.get(date(d.year - 1, d.month, d.day))
                if prev is None or prev[0] == 0:
                    continue
                value, avail = v / prev[0] - 1, max(seen, prev[1])
            elif s.transform == "pct":
                value, avail = v / 100, seen
            else:
                value, avail = v * s.scale, seen
            out.append(Fact(key=s.key, value=value, unit=s.unit, period=_period(d, s.freq),
                            as_of=avail, source_id=sid, method=Method.REPORTED,
                            currency="USD" if s.unit == "美元" else None))
    return out


def history(series_id: str, start: date, end: date, store) -> list[tuple[date, Decimal]]:
    return _history(series_id, start, end, store)[0]


def _history(series_id: str, start: date, end: date, store) -> tuple[list[tuple[date, Decimal]], str]:
    """不修订的行情类序列（如标普 500 SP500）的普通历史：不带版本参数，截到 end。返回 (各日取值, 快照编号)。

    这类序列取「当时版本」没有意义（指数不会被修订），日度又会撞上 FRED 单次两千个版本的上限。"""
    public = {"series_id": series_id, "file_type": "json",
              "observation_start": start.isoformat(), "observation_end": end.isoformat()}
    try:
        r = requests.get(URL, params={**public, "api_key": _key()}, timeout=TIMEOUT)
    except requests.RequestException as e:
        raise MacroUnavailable(f"FRED {series_id} 网络错误 {e.__class__.__name__}") from None
    if r.status_code != 200:
        raise MacroUnavailable(f"FRED {series_id} HTTP {r.status_code}")
    body = r.json()
    snap = store.save(source=f"fred_{series_id.lower()}_history", payload=body, url=URL,
                      fetched_at=datetime.now(), params=public)
    return [(date.fromisoformat(o["date"]), Decimal(o["value"])) for o in body.get("observations") or []
            if o.get("value") not in (None, "", ".")], snap


def fetch_industry_stats(ff49: int, as_of: date, store) -> tuple[list[Fact], list[str]]:
    """本司 FF49 行业的官方统计（当时版本）。单个序列失败只记说明。"""
    facts, notes = [], []
    for sid in dict.fromkeys(s.series_id for s in industry_series(ff49)):
        try:
            facts += [f for f in fetch_series_asof(sid, as_of, store) if f.key.startswith("macro.ind_")]
        except MacroUnavailable as e:
            notes.append(str(e))
    return facts, notes


CAGR_YEARS = 5
_QLABEL = re.compile(r"^(\d{4})Q([1-4])S$")


def nominal_gdp_cagr(facts: list[Fact]) -> list[Fact]:
    """名义 GDP 的五年复合增速（与 A 股 `macro._nominal_cagr` 同一用途：生命周期与永续增长率的
    参照系）。**同季对同季**：季调年化水平值也带残余季节性，跨季比不干净。每个季度各出一条，
    时点取两端较晚的公布日 —— 账本按 as_of 自然取到当时可见的最新一条。"""
    lv = {}
    for f in facts:
        m = _QLABEL.match(f.period) if f.key == "macro.gdp_nominal" else None
        if m:
            lv[(int(m.group(1)), int(m.group(2)))] = f
    out = []
    for (y, q), end in sorted(lv.items()):
        start = lv.get((y - CAGR_YEARS, q))
        if start is None or start.value <= 0:
            continue
        out.append(Fact(key="macro.gdp_nominal_cagr",
                        value=(end.value / start.value) ** (Decimal(1) / CAGR_YEARS) - 1,
                        unit="ratio", period=end.period, as_of=max(start.as_of, end.as_of),
                        source_id=end.source_id, method=Method.COMPUTED,
                        derived_from=(f"macro.gdp_nominal@{start.period}", f"macro.gdp_nominal@{end.period}")))
    return out


def fetch_policy_rate(as_of: date, store) -> list[Fact]:
    """联邦基金利率目标区间上限（DFEDTARU）。事后不修订，用普通历史；每天一条且多数不变，
    只留起点、每次变动与最新一天（近三年）。"""
    pts, sid = _history("DFEDTARU", as_of - timedelta(days=366 * 3), as_of, store)
    keep = [x for i, x in enumerate(pts) if i in (0, len(pts) - 1) or x[1] != pts[i - 1][1]]
    return [Fact(key="rate.fed_upper", value=v / 100, unit="ratio", period=d.isoformat(), as_of=d,
                 source_id=sid, method=Method.REPORTED) for d, v in keep]


def fetch_us_macro(as_of: date, store) -> tuple[list[Fact], list[str]]:
    """登记表全部序列。单个序列失败只记说明 —— 宏观是背景，不是主线。缺 key 整体不可用。"""
    _key()
    facts, notes = [], []
    for sid in dict.fromkeys(s.series_id for s in US_MACRO):
        try:
            facts += fetch_series_asof(sid, as_of, store)
        except MacroUnavailable as e:
            notes.append(str(e))
    try:
        facts += fetch_policy_rate(as_of, store)
    except MacroUnavailable as e:
        notes.append(str(e))
    return facts + nominal_gdp_cagr(facts), notes


class UsMacroSnapshot(MacroSnapshot):
    """美国宏观图景。指标名不写数字（「十年减两年」而非「10Y−2Y」）—— 提示词里的
    裸数字会被审计驳回，标签本身也不例外。"""

    _SHOWN = (("macro.term_spread", "期限利差（十年减两年）"),
              ("macro.hy_spread", "高收益债利差"),
              ("macro.initial_claims", "首次申领失业金人数"),
              ("macro.building_permits", "新屋开工许可"),
              ("macro.consumer_sentiment", "密歇根消费者信心"),
              ("macro.philly_fed_mfg", "费城联储制造业景气（扩散指数）"),
              ("macro.empire_state_mfg", "纽约联储制造业景气（扩散指数）"),
              ("macro.gdp_real_yoy", "实际 GDP 同比"),
              ("macro.gdp_nominal_yoy", "名义 GDP 同比"),
              ("macro.industrial_production_yoy", "工业产出同比"),
              ("macro.retail_sales_yoy", "零售销售同比"),
              ("macro.ppi_yoy", "PPI 同比"),
              ("macro.corporate_profits_yoy", "企业税后利润同比"),
              ("macro.inventory_sales_ratio", "库存销售比"),
              ("macro.unemployment", "失业率"),
              ("macro.cpi_yoy", "CPI 同比"),
              ("macro.usd_index", "广义美元指数"),
              ("macro.usd_index_yoy", "广义美元指数同比"))
    _classify = staticmethod(classify)
    _GROUPS = (LEADING, COINCIDENT, LAGGING, FX)

    @staticmethod
    def _fmt(f: Fact) -> str:
        from ir_agent.citation import format_value

        if f.unit == "ratio":
            return f"{f.value * 100:.2f}%"
        if f.unit == "index":
            return f"{f.value:.1f}"
        return format_value(f)
