"""非上市股权按账面计入非经营资产、移出投入资本，不与权益法和长期投资重复（2026-12-24）。不联网。"""
import pandas as pd
import pytest

import private_equity as PE

E = "2026-01-25"


def _bal(onca=30000.0, lti=0.0, priv=22251.0):
    return pd.DataFrame({"其他非流动资产": [onca], "长期投资": [lti], "非上市股权投资": [priv]}, index=[E])


def _g(**tags):
    return {t: {"units": {"USD": [dict(end=E, val=v * 1e6, form="10-K", filed="2026-02-20")]}} for t, v in tags.items()}


def test_从倒挤项移到长期投资_合计不变():
    b = _bal()
    v, note = PE.reclass({}, b, [E])
    assert v == 22251 and b.loc[E, "其他非流动资产"] == 7749 and b.loc[E, "长期投资"] == 22251 and "账面" in note


def test_长期投资合计标签已含它时不重复移():
    b = _bal(lti=50000.0)
    v, note = PE.reclass(_g(LongTermInvestments=50000, EquityMethodInvestments=20000), b, [E])
    assert v == 0 and b.loc[E, "长期投资"] == 50000 and "已含" in note


def test_长期投资合计装不下两者时照移():
    b = _bal(lti=25000.0)
    assert PE.reclass(_g(LongTermInvestments=25000, EquityMethodInvestments=20000), b, [E])[0] == 22251


def test_倒挤项装不下时不移_写明():
    b = _bal(onca=1000.0)
    v, note = PE.reclass({}, b, [E])
    assert v == 0 and b.loc[E, "其他非流动资产"] == 1000 and "没有计入" in note


def test_没有这一项():
    b = _bal(priv=float("nan"))
    assert PE.reclass({}, b, [E]) == (0.0, "")


def test_只认没有市价的股权标签():
    """EquitySecuritiesFVNINoncurrent 多为有市价的长期证券，可能已在长期投资里（苹果式标签），不拿它兜底。"""
    import us_data as D
    assert D.TAGS_BS[PE.COL] == [PE.TAG]


def test_缺值是None时按没有处理():
    b = _bal().astype(object)
    b.loc[E, PE.COL] = None
    assert PE.reclass({}, b, [E]) == (0.0, "")


def test_谷歌式标签_OtherLongTermInvestments_也是合计():
    b = _bal(onca=50000.0, lti=37982.0, priv=35531.0)
    v, note = PE.reclass(_g(OtherLongTermInvestments=37982, EquityMethodInvestments=2000), b, [E])
    assert v == 0 and b.loc[E, "长期投资"] == 37982 and "已含" in note


def test_苹果式标签_只含有价证券_不算合计():
    b = _bal(onca=78000.0, lti=80213.0, priv=2700.0)
    assert PE.reclass(_g(MarketableSecuritiesNoncurrent=80213, OtherLongTermInvestments=5000), b, [E])[0] == 2700
