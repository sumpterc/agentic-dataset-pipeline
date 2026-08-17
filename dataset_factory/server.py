from __future__ import annotations

import argparse
import os

import uvicorn

from .web import create_app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Dataset Factory local dashboard and MCP server")
    parser.add_argument("--host", default=os.environ.get("DATASET_FACTORY_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("DATASET_FACTORY_PORT", "8765")))
    args = parser.parse_args(argv)
    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
