import os
import platform
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path


@dataclass(frozen=True)
class Environment:
    working_dir: str
    platform: str
    date: str
    git_status: str
    version: str
    model: str
    architecture: str = ""
    shell: str = ""

    def render(self) -> str:
        values = (
            ("工作目录", self.working_dir),
            ("平台", self.platform),
            ("架构", self.architecture),
            ("命令 Shell", self.shell),
            ("日期", self.date),
            ("Git", self.git_status),
            ("版本", self.version),
            ("模型", self.model),
        )
        return "环境信息\n" + "\n".join(
            f"{key}: {value}" for key, value in values if value
        )


def _command_shell() -> str:
    if os.name == "nt":
        # Match the Windows shell selected by subprocess(shell=True).
        shell = os.environ.get("ComSpec") or os.path.join(
            os.environ.get("SystemRoot", ""), "System32", "cmd.exe"
        )
        if not os.path.isabs(shell):
            return ""
        display_name = os.path.basename(shell)
    else:
        shell = "/system/bin/sh" if hasattr(sys, "getandroidapilevel") else "/bin/sh"
        display_name = shell
    return display_name if os.path.isfile(shell) and os.access(shell, os.X_OK) else ""


def gather_environment(
    version: str, model: str, root: Path | None = None
) -> Environment:
    try:
        working_dir = str(root) if root is not None else os.getcwd()
    except OSError:
        working_dir = ""
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "status", "--porcelain"],
            cwd=root,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=2,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        git_status = (
            f"{len(result.stdout.splitlines())} 个工作区改动条目"
            if result.returncode == 0
            else ""
        )
    except (OSError, subprocess.TimeoutExpired):
        git_status = ""
    return Environment(
        working_dir,
        sys.platform,
        date.today().isoformat(),
        git_status,
        version,
        model,
        architecture=platform.machine(),
        shell=_command_shell(),
    )
