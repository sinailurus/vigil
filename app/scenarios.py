# -*- coding: utf-8 -*-
"""寿命情景估算。

预算 = 标称容量 × 0.96 × P/E ÷ 写放大；年数 = 预算 ÷ 日写入。
这是社区口径的情景参考，不是寿命预测，界面要带这句免责说明。
"""


def build(capacity_bytes, gb_per_day, pe_list, waf_list, current):
    capacity_gb = capacity_bytes / 1e9
    cells = []
    for pe in pe_list:
        for waf in waf_list:
            budget_tb = capacity_gb * 0.96 * pe / waf / 1000
            years = None
            if gb_per_day and gb_per_day > 0:
                years = round(budget_tb * 1000 / gb_per_day / 365, 1)
            cells.append({"pe": pe, "waf": waf,
                          "budget_tb": round(budget_tb, 1), "years": years})
    return {
        "gb_per_day": round(gb_per_day, 2) if gb_per_day else 0,
        "capacity_gb": round(capacity_gb, 1),
        "pe": list(pe_list), "waf": list(waf_list),
        "current": {"pe": current.get("pe"), "waf": current.get("waf")},
        "cells": cells,
    }
