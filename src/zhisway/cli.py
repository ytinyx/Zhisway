import sys
from pathlib import Path

from .config import ConfigError, load
from .llm.call_log import ModelCallLog
from .tui.app import ZhiswayApp
from .tui.view import NoAltScreenDriver


def main() -> None:
    work_dir = Path.cwd()
    try:
        config = load(work_dir / ".zhisway" / "config.yaml")
    except ConfigError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None

    call_log = ModelCallLog(work_dir)
    try:
        ZhiswayApp(
            config.providers, driver_class=NoAltScreenDriver, call_log=call_log
        ).run()
    except KeyboardInterrupt:
        return
    except Exception:  # noqa: BLE001
        print("无法启动 Zhisway，请检查终端环境和模型配置。", file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        call_log.close()
