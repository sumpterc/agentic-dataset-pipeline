from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .hashing import write_json_atomic
from .store import default_home


NAME_PATTERN = re.compile(r"[A-Z][A-Z0-9_]{1,63}")


def _path(home: Path | None = None) -> Path:
    return (home or default_home()) / "credentials.json"


def names(home: Path | None = None) -> set[str]:
    path = _path(home)
    if not path.is_file():
        return set()
    value = json.loads(path.read_text(encoding="utf-8"))
    return set(value) if isinstance(value, dict) else set()


def get(name: str, home: Path | None = None) -> str | None:
    if os.environ.get(name):
        return os.environ[name]
    path = _path(home)
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    result = value.get(name) if isinstance(value, dict) else None
    return str(result) if result else None


def set_value(name: str, value: str | None, home: Path | None = None) -> None:
    if not NAME_PATTERN.fullmatch(name):
        raise ValueError("credential name must be an uppercase environment-style name")
    path = _path(home)
    current: dict[str, str] = {}
    if path.is_file():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            current = {str(key): str(item) for key, item in loaded.items()}
    if value:
        current[name] = value
    else:
        current.pop(name, None)
    write_json_atomic(path, current)
    path.chmod(0o600)
