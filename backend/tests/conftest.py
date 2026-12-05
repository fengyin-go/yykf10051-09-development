"""测试环境：数据库指到临时目录，每个用例前重建示例数据。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="workbench-tests-"))
os.environ["WORKBENCH_DB"] = str(_TMP / "workbench.sqlite3")

import pytest

from app.store import store


@pytest.fixture(autouse=True)
def reset_store():
    """直接按路径重建库文件，领域模块无需重新导入即可看到干净的示例数据。"""
    path = store.path
    if path.exists():
        path.unlink()
    store.__init__()
    yield
