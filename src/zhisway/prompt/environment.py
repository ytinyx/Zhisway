import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Environment:
    working_dir: str
    platform: str
    date: str
    git_status: str
    version: str
    model: str

    def render(self) -> str:
        values = (
            ("工作目录", self.working_dir),
            ("平台", self.platform),
            ("日期", self.date),
            ("Git", self.git_status),
            ("版本", self.version),
            ("模型", self.model),
        )
        return "环境信息\n" + "\n".join(
            f"{key}: {value}" for key, value in values if value
        )


def gather_environment(version: str, model: str) -> Environment:
    try:
        working_dir = os.getcwd()
    except OSError:
        working_dir = ""
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "status", "--porcelain"],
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
        working_dir, sys.platform, date.today().isoformat(), git_status, version, model
    )
