"""pytest 全局配置：在导入 app 之前把 SQLite 指到临时库。"""

import os
import pathlib
import tempfile

_TMP = pathlib.Path(tempfile.mkdtemp(prefix="chuanzong-pytest-"))
os.environ["THREADING_DB"] = str(_TMP / "test_threading.db")
