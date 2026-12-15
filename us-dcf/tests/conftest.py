import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load_cal(name: str = "cal_AAPL.json") -> dict:
    """读回校准固件（JSON；DataFrame 以 split 形式存，不用 pickle —— 跨 pandas 版本会坏）。"""
    import copy
    import io
    import json
    from pathlib import Path

    import pandas as pd

    def dec(o):
        if isinstance(o, dict):
            if "__df__" in o:
                return pd.read_json(io.StringIO(json.dumps(o["__df__"])), orient="split")
            if "__sr__" in o:
                return pd.read_json(io.StringIO(json.dumps(o["__sr__"])), orient="split", typ="series")
            if o.get("__nan__"):
                return float("nan")
            return {k: dec(v) for k, v in o.items()}
        if isinstance(o, list):
            return [dec(v) for v in o]
        return o

    raw = json.loads((Path(__file__).parent / "fixtures" / name).read_text(encoding="utf-8"))
    return copy.deepcopy(dec(raw))


# 断网守卫复用仓库 tests/conftest.py 的同一份（审查 2026-12-14 3.19）：按路径加载，从哪个目录跑 pytest 都生效。
import importlib.util as _ilu
import pathlib as _pl
import sys as _sys

_p = _pl.Path(__file__).resolve().parents[2] / "tests" / "conftest.py"
_m = _sys.modules.get("_repo_net_guard")      # 已加载过就复用同一份（推迟次要 #16）
if _m is None:
    _spec = _ilu.spec_from_file_location("_repo_net_guard", _p)
    _m = _ilu.module_from_spec(_spec)
    _sys.modules["_repo_net_guard"] = _m
    _spec.loader.exec_module(_m)
_no_network = _m._no_network
NetworkBlocked = _m.NetworkBlocked
