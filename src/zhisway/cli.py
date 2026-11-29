import sys
from pathlib import Path

from .config import ConfigError, load
from .llm.call_log import ModelCallLog
from .permission.engine import new_engine
from .tool import new_default_registry
from .tui.app import ZhiswayApp
from .tui.view import NoAltScreenDriver


def main() -> None:
    work_dir = Path.cwd()
    try:
        config = load(work_dir / ".zhisway" / "config.yaml")
    except ConfigError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None

    secrets = tuple(provider.api_key for provider in config.providers)
    call_log = ModelCallLog(work_dir, secrets=secrets)
    try:
        ZhiswayApp(
            config.providers,
            new_default_registry(work_dir),
            driver_class=NoAltScreenDriver,
            call_log=call_log,
            permission_engine=new_engine(work_dir),
        ).run()
    except KeyboardInterrupt:
        return
    except Exception:  # noqa: BLE001
        print("无法启动 Zhisway，请检查终端环境和模型配置。", file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        call_log.close()
