"""折现率输入（spec 2026-12-22-discount-rate-inputs）：按分析时点取，逐级退回，用了常量必须说得出来。

NVDA-1221：FRED 网页版 CSV 拒绝了请求，代码静默改用 4.25%（实际 4.98%），每股高估约 8%。"""
import datetime as dt
import json

import pytest

import us_data as D
import us_rates as R
import valuation_lib as VL

AS = dt.date(2026, 12, 21)
CSV = 'Date,"1 Mo","10 Yr","30 Yr"\n12/21/2026,4.1,5.02,5.4\n12/18/2026,4.1,4.98,5.4\n12/17/2026,4.1,4.99,5.4\n'
RATINGS = "<p>Date of Analysis : Data used is as of January 2026</p><table><tr><td>6.5</td><td>Aa2/AA</td><td>0.55%</td></tr><tr><td>8.50</td><td>Aaa/AAA</td><td>0.40%</td></tr></table>"


class Net:
    """按主机给回答；没登记的主机抛错。记录请求过的网址。"""

    def __init__(self, **by):
        self.by, self.urls = by, []

    def __call__(self, url, hdr=None, **kw):
        self.urls.append(url)
        for k, v in self.by.items():
            if k in url:
                v = v(url) if callable(v) else v
                return v.encode() if isinstance(v, str) else v
        raise D.DataError("请求失败")


@pytest.fixture
def net(monkeypatch, tmp_path):
    monkeypatch.setenv("FRED_API_KEY", "FREDSECRET"); monkeypatch.setenv("FMP_API_KEY", "FMPSECRET")
    monkeypatch.setattr(D, "_CACHE", str(tmp_path))

    def use(**by):
        n = Net(**by); monkeypatch.setattr(D, "_get", n); return n
    return use


def _fred(*obs):
    return json.dumps({"observations": [{"date": d, "value": v} for d, v in obs]})


def test_上游给了就用上游的_不联网(net):
    n = net()
    x = R.riskfree(AS, dict(value=0.0499, date="2026-12-17", source="账本 FRED DGS10"))
    assert (x["value"], x["date"], x["status"], x["name"]) == (0.0499, "2026-12-17", "live", "无风险利率") and n.urls == []


def test_FRED官方接口_按时点取_跳过缺值(net):
    n = net(**{"api.stlouisfed.org": _fred(("2026-06-30", "."), ("2026-06-29", "4.38"))})
    x = R.riskfree(dt.date(2026, 6, 30))
    assert (x["value"], x["date"], x["status"]) == (0.0438, "2026-06-29", "live")
    assert "realtime_end=2026-06-30" in n.urls[0] and "observation_end=2026-06-30" in n.urls[0]
    assert all("fredgraph" not in u for u in n.urls)


def test_FRED不行_退到财政部_只用早于时点的(net):
    x = (n := net(treasury=CSV)) and R.riskfree(AS)
    assert (x["value"], x["date"], x["status"]) == (0.0498, "2026-12-18", "backup")
    assert "财政部" in x["source"] and "SECRET" not in str(x) and len(n.urls) >= 2


def test_一月初财政部当年文件为空_读上一年(net):
    head = CSV.split("\n")[0] + "\n"
    net(treasury=lambda u: CSV if "/2026/" in u else head)
    x = R.riskfree(dt.date(2027, 1, 2))
    assert x["date"] == "2026-12-21" and x["value"] == 0.0502


def test_再退到FMP(net):
    net(financialmodelingprep=json.dumps([{"date": "2026-12-21", "year10": 5.02}, {"date": "2026-12-18", "year10": 4.98}]))
    x = R.riskfree(AS)
    assert (x["value"], x["date"], x["status"]) == (0.0498, "2026-12-18", "backup") and "FMP" in x["source"]


def test_全部失败才用常量_说清试过哪些(net):
    net()
    x = R.riskfree(AS)
    assert (x["value"], x["status"], x["date"]) == (0.0425, "constant", "")
    assert all(s in x["why"] for s in ("FRED", "财政部", "FMP")) and "SECRET" not in str(x)


def test_没有key时跳过_不崩(net, monkeypatch):
    monkeypatch.delenv("FRED_API_KEY"); monkeypatch.delenv("FMP_API_KEY")
    n = net()
    x = R.riskfree(AS)
    assert x["status"] == "constant" and "未设置" in x["why"]
    assert not any("stlouisfed" in u or "financialmodelingprep" in u for u in n.urls)


@pytest.mark.parametrize("d", ["2026-12-01", "2026-12-22"])
def test_过旧或晚于时点的都不用(net, d):
    net(**{"api.stlouisfed.org": _fred((d, "4.5"))})
    assert R.riskfree(AS)["status"] == "constant"


def test_利差_上游查到就用_没有再退到Damodaran_再退常量(net):
    asked = []
    x = R.spread("AAA", AS, lambda sid: asked.append(sid) or (0.0047, "2026-12-18"))
    assert (x["value"], x["status"], asked) == (0.0047, "live", ["BAMLC0A1CAAA"]) and "AAA" in x["source"]
    net(ratings=RATINGS)
    x = R.spread("AA", AS, lambda sid: None)
    assert (x["value"], x["status"]) == (0.0055, "backup") and "Damodaran" in x["source"]
    net(ratings="<html>改版了</html>")
    x = R.spread("BBB", AS, lambda sid: None)
    assert (x["value"], x["status"]) == (0.0100, "constant") and "Damodaran" in x["why"]


def test_单独运行时利差走FRED官方接口(net):
    n = net(**{"api.stlouisfed.org": _fred(("2026-12-18", "0.47"))})
    x = R.spread("AAA", AS)
    assert (x["value"], x["status"]) == (0.0047, "live") and "BAMLC0A1CAAA" in n.urls[0]


def test_债务成本用传入的利差():
    k = VL.cost_of_debt(0.0498, 9.0, spread_fn=lambda r: dict(value=0.0047, source=f"{r} 序列", status="live"))
    assert k["kd"] == pytest.approx(0.0545) and k["source"] == "AAA 序列" and k["spread_input"]["status"] == "live"


def _erp_book(tmp_path):
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.title = "Historical ERP"
    ws.append(["Month", "T.Bond Rate", "ERP (T12m)"])
    for d, v in ((dt.datetime(2026, 6, 1), .0420), (dt.datetime(2026, 11, 1), .0401), (dt.datetime(2026, 12, 1), .0397)):
        ws.append([d, .045, v])
    p = tmp_path / "x.xlsx"; wb.save(p); return p.read_bytes()


def test_ERP取不晚于时点的那个月(net, tmp_path):
    net(ERPbymonth=_erp_book(tmp_path))
    assert (D.damodaran_erp()["erp"], D.damodaran_erp(as_of=AS)["erp"]) == (.0397, .0397)
    x = D.damodaran_erp(as_of=dt.date(2026, 11, 20))
    assert (x["erp"], x["date"], x["status"]) == (.0401, "2026-11-01", "live")


def test_ERP取不到_标常量(net):
    net()
    assert D.damodaran_erp(as_of=AS)["status"] == "constant"


@pytest.mark.parametrize("key,say", [("", "没有设置 FMP_API_KEY"), ("K", "FMP 没有该公司的分地域收入")])
def test_地区溢价取不到时说清原因(monkeypatch, key, say):
    monkeypatch.setenv("FMP_API_KEY", key)
    monkeypatch.setattr(D, "country_risk_premiums", lambda: {"us_crp": 0.002, "by_country": {"X": 1}, "by_region": {}, "source": ""})
    monkeypatch.setattr(D, "revenue_geography", lambda t: None)
    g = D.geo_weighted_erp("CAT", 0.04)
    assert not g["ok"] and say in g["note"] and "退回纯美国 ERP" in g["note"]


# ── 代码审查 2026-12-22 的修复 ──
def test_一月初当年文件404_仍用上一年的(net):
    def f(u):
        if "/2027/" in u:
            raise D.DataError("404")
        return CSV
    net(treasury=f)
    x = R.riskfree(dt.date(2027, 1, 2))
    assert (x["value"], x["date"], x["status"]) == (0.0502, "2026-12-21", "backup")


def test_Damodaran评级表晚于时点的不用_日期写表的年月(net):
    net(ratings=RATINGS)
    assert R.spread("AAA", AS, lambda s: None)["date"] == "2026-01"
    x = R.spread("AAA", dt.date(2025, 3, 3), lambda s: None)
    assert x["status"] == "constant" and "晚于分析时点" in x["why"]


def test_错误页不进缓存_恢复后能取到(net):
    net(ratings="<html>请先验证</html>", ERPbymonth=b"<html>")
    assert R.spread("AAA", AS, lambda s: None)["status"] == "constant" == D.damodaran_erp(as_of=AS)["status"]
    n = net(ratings=RATINGS)
    assert R.spread("AAA", AS, lambda s: None)["status"] == "backup"
    D.damodaran_erp(as_of=AS)
    assert any("ERPbymonth" in u for u in n.urls)          # 没有拿缓存里的错误页充数


def test_上游说明的失败原因带出来(net):
    net()
    def look(sid):
        raise LookupError("FRED 不可用：未设置 FRED_API_KEY")
    assert "未设置 FRED_API_KEY" in R.spread("AAA", AS, look)["why"]


def test_ERP用常量而地区加权成功时_写明是加权前的基准():
    import us_calibrate as C
    erp = dict(erp=.0409, date="取数失败", source="x", status="constant")
    names = [i["name"] for i in C._rate_inputs(R.item("无风险利率", .05, "", "", "live"), R.item("信用利差", .005, "", "", "live"), erp, {"ok": True})]
    assert names[-1] == "股权风险溢价（地区加权前的基准）"
