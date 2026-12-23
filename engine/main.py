"""One local worker per desktop window. Newline-delimited UTF-8 JSON on stdio."""

import json
import os
import sys
import threading
from pathlib import Path

if not __package__ and not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine.console import Console


def serve():
    sys.stdin.reconfigure(encoding="utf-8-sig")
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    writer = threading.Lock()

    def send(payload):
        with writer:
            print(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                flush=True,
            )

    home = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "DroidQuay"
    console = Console(home, send, demo="--demo" in sys.argv[1:])
    try:
        for line in sys.stdin:
            request_id = None
            try:
                msg = json.loads(line)
                request_id = msg["id"]
                with console.lock:
                    result = console.handle(msg)
                    send(dict(id=request_id, ok=True, result=result))
            except (KeyError, TypeError, AttributeError) as exc:
                send(
                    dict(
                        id=request_id,
                        ok=False,
                        error=f"无效的请求或已失效的数据 · {exc}",
                    )
                )
            except Exception as exc:
                send(
                    dict(id=request_id, ok=False, error=str(exc) or type(exc).__name__)
                )
    finally:
        console.shutdown()


if __name__ == "__main__":
    serve()
