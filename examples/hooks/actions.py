import argparse
import json
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description="Run a sample Zhisway hook action.")
    parser.add_argument("action", choices=("block", "format"))
    action = parser.parse_args().action
    if action == "block":
        print("发布保护文件请通过项目的发布流程修改。", file=sys.stderr)
        return 2

    payload = json.load(sys.stdin)
    root = Path.cwd().resolve()
    target = (root / payload["tool_input"]["path"]).resolve()
    if (
        not target.is_relative_to(root)
        or target.suffix != ".py"
        or not target.is_file()
    ):
        print("目标需要是当前工作区内的现有 Python 文件。", file=sys.stderr)
        return 1
    return subprocess.run(
        [sys.executable, "-m", "ruff", "format", "--", str(target)], check=False
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
