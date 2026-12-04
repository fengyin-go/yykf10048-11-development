"""Pytest 隔离环境：每个测试会话使用独立 SQLite 文件，避免本机运行数据互相污染。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TEST_DB = Path(tempfile.mkdtemp(prefix="workbench-pytest-")) / "workbench.sqlite3"
os.environ.setdefault("WORKBENCH_DB", str(_TEST_DB))
