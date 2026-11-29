import sys
from pathlib import Path

from .config import ConfigError, load
from .tui.app import ZhiswayApp
from .tui.view import NoAltScreenDriver


def main() -> None:
    try:
        config = load(Path.cwd() / ".zhisway" / "config.yaml")
    except ConfigError as error:
        print(error, file=sys.stderr)
        raise SystemExit(1) from None

    try:
        ZhiswayApp(config.providers, driver_class=NoAltScreenDriver).run()
    except KeyboardInterrupt:
        return
    except Exception:  # noqa: BLE001
        print("无法启动 Zhisway，请检查终端环境和模型配置。", file=sys.stderr)
        raise SystemExit(1) from None
