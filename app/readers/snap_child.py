# -*- coding: utf-8 -*-
"""进程写入快照子进程入口：python app/readers/snap_child.py

由 sampler._snapshot_with_timeout 以绝对路径 + 显式 PYTHONPATH 调起，
独立解释器读快照、JSON 输出、退出。JSON 对象键只能为字符串，父进程
加载后负责转回 int（见 sampler._snapshot_with_timeout）。
"""
import json
import sys


def main():
    from app.readers import procio  # PYTHONPATH 指向镜像 /app
    print(json.dumps(procio.read_proc_io()))


if __name__ == "__main__":
    main()
