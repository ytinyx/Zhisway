"""Start the desktop backend using a private stdin handshake and loopback socket."""

import asyncio
import json
import os
import socket
import sys
import threading
from pathlib import Path

import uvicorn

from zhisway.desktop_api.app import create_app


async def serve(token: str) -> None:
    profile = os.environ.get("ZHISWAY_DESKTOP_PROFILE_DIR")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(token, profile_dir=Path(profile) if profile else None),
                access_log=False,
                log_level="warning",
                timeout_graceful_shutdown=5,
                workers=1,
            )
        )
        loop = asyncio.get_running_loop()

        def watch_host() -> None:
            try:
                sys.stdin.buffer.read()
            finally:
                loop.call_soon_threadsafe(setattr, server, "should_exit", True)

        threading.Thread(target=watch_host, daemon=True).start()
        print(json.dumps({"port": listener.getsockname()[1]}), flush=True)
        await server.serve(sockets=[listener])


if __name__ == "__main__":
    token = sys.stdin.readline().strip()
    if not token:
        raise SystemExit("未收到桌面宿主凭据。")
    asyncio.run(serve(token))
