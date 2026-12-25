"""Start the local Studio workbench and open it in the default browser."""

import os
import webbrowser
from pathlib import Path
from threading import Thread

import uvicorn

HOST, PORT = "127.0.0.1", 8765
URL = f"http://{HOST}:{PORT}"


def load_env(path):
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not key.isidentifier():
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ.setdefault(key, value)


class StudioServer(uvicorn.Server):
    async def startup(self, sockets=None):
        await super().startup(sockets=sockets)
        if self.started:
            Thread(target=webbrowser.open, args=(URL,), daemon=True).start()


def main():
    load_env(Path(__file__).resolve().parents[1] / ".env")
    config = uvicorn.Config("studio.gacha_web.app:create_app", factory=True,
                            host=HOST, port=PORT, access_log=False)
    StudioServer(config).run()


if __name__ == "__main__":
    main()
