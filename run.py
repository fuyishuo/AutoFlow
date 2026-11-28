"""最短启动入口。

    cd D:\\PythonProjects\\AutoProject
    .venv\\Scripts\\python.exe run.py

注意 sys.path 顺序：
    script 所在目录（AutoProject/）会被 Python 自动放在 sys.path[0]。
    为了让 `import AutoProject` 命中"包"，必须把父目录
    （D:\\PythonProjects）放到 sys.path[0]，且不能被同名目录干扰。
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent      # .../AutoProject
_PARENT = _HERE.parent                       # .../PythonProjects

# 把父目录放到最前，移除 script 目录，避免 `AutoProject` 解析到自身
sys.path = [p for p in sys.path if Path(p or ".").resolve() != _HERE]
sys.path.insert(0, str(_PARENT))

from AutoProject.main import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
