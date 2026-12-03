# -*- coding: utf-8 -*-
"""测试环境。必须在导入 app 模块前设置环境变量（config 在 import 时读取）。"""
import os
import shutil
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIXTURES = os.path.join(BASE, "tests", "fixtures")

os.environ["VIGIL_SYS_ROOT"] = os.path.join(FIXTURES, "host", "sys")
os.environ["VIGIL_PROC_ROOT"] = os.path.join(FIXTURES, "host", "proc")
os.environ["VIGIL_DATA_DIR"] = "/tmp/vigil-test-data"
os.environ["VIGIL_PORT"] = "8690"

if BASE not in sys.path:
    sys.path.insert(0, BASE)

shutil.rmtree("/tmp/vigil-test-data", ignore_errors=True)
