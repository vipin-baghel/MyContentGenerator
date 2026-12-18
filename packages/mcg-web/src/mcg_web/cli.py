"""`mcg-web serve`: the operator UI on this machine. PRD 12.

Binds to 127.0.0.1 only: this process starts runs that bill your Claude and
Antigravity logins and drive your GPU, and it has no accounts.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from mcg_core.infra.env import load_env


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mcg-web", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="start the web UI")
    serve.add_argument(
        "--batches-root", default="batches", help="folder of batches (default batches)"
    )
    serve.add_argument(
        "--workspace", default=".mcg", help="job records and logs (default .mcg)"
    )
    serve.add_argument("--port", type=int, default=8090)
    args = parser.parse_args(argv)

    import uvicorn

    from mcg_web.app import Settings
    from mcg_web.studio import create_studio

    load_env()
    settings = Settings(Path(args.batches_root), Path(args.workspace))
    app = create_studio(settings, port=args.port)
    print(
        f"MyContentGenerator: http://127.0.0.1:{args.port}  (batches: {settings.batches_root})"
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
