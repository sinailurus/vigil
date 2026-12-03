# -*- coding: utf-8 -*-
"""情景表单测：公式、边界（零写入）、当前情景标记。"""
from app.scenarios import build


def test_basic_matrix():
    # 62.5GB × 0.96 × 1000 ÷ 5 ÷ 1000 ≈ 12.0 TB；4 GB/天 ≈ 8.2 年
    d = build(62_500_000_000, 4.0, [1000, 3000], [1, 3, 5], {"pe": 1000, "waf": 5})
    assert len(d["cells"]) == 6
    c = next(x for x in d["cells"] if x["pe"] == 1000 and x["waf"] == 5)
    assert c["budget_tb"] == 12.0
    assert c["years"] == round(12.0 * 1000 / 4.0 / 365, 1)
    assert d["current"] == {"pe": 1000, "waf": 5}
    assert d["capacity_gb"] == 62.5


def test_zero_write():
    d = build(64_000_000_000, 0, [1000], [1], {"pe": 1000, "waf": 1})
    assert d["cells"][0]["years"] is None
    assert d["gb_per_day"] == 0


def test_pe3000_waf1_budget():
    d = build(62_500_000_000, 10.0, [1000, 3000], [1], {"pe": 3000, "waf": 1})
    c = next(x for x in d["cells"] if x["pe"] == 3000)
    assert c["budget_tb"] == round(62.5 * 0.96 * 3000 / 1 / 1000, 1)
