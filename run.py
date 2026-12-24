"""インストールせずに動かすための入口。起動.bat から呼ぶ。"""

import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
runpy.run_module("tokenusage", run_name="__main__")
