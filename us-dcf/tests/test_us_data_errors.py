"""us_data 报错信息不带查询串（审查 2026-12-14 3.14）：此前 `url[:80]` 恰好截在 apikey= 之前，
换端点或参数顺序就会把 key 带进报错。"""
import os
import sys
import urllib.error
import urllib.request

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import us_data  # noqa: E402


def test_DataError不带查询串(monkeypatch):
    def boom(*a, **k):
        raise urllib.error.URLError("boom")
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    monkeypatch.setattr(us_data.time, "sleep", lambda s: None)
    with pytest.raises(us_data.DataError) as e:
        us_data._get("https://x.example/api/v3/income?a=1&apikey=SECRET&b=2", hdr={"User-Agent": "t"}, retries=1)
    msg = str(e.value)
    assert "SECRET" not in msg and "apikey" not in msg and "https://x.example/api/v3/income" in msg
