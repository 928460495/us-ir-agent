"""蒙特卡洛相关系数：观测数要传出来，不足五个用 0（2026-12-23）。"""
import numpy as np
import pytest

import us_calibrate as C


def test_不足五个观测用零并保留观测数():
    assert C.growth_margin_rho([.1, .2, .3, .1], [.5, .6, .61, .7, .5]) == (0.0, 4)


def test_五个及以上照算():
    g, m = [.1, .2, .3, .1, .4], [.5, .6, .61, .7, .5, .8]
    rho, n = C.growth_margin_rho(g, m)
    assert n == 5 and rho == pytest.approx(np.corrcoef(g, m[1:])[0, 1])


def test_波动为零时用零():
    assert C.growth_margin_rho([.1] * 5, [.5] * 6)[0] == 0.0
