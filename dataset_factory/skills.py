from __future__ import annotations

import os
import re
from pathlib import Path


SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def skills_root() -> Path:
    repository = Path(__file__).resolve().parent.parent / "skills"
    bundled = Path(__file__).resolve().parent / "bundled_skills"
    return Path(
        os.environ.get(
            "DATASET_FACTORY_SKILLS",
            str(repository if repository.is_dir() else bundled),
        )
    )


def installed_skills() -> list[dict[str, str]]:
    result = []
    root = skills_root()
    if not root.is_dir():
        return result
    for path in sorted(root.glob("*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        matched = re.search(r"(?m)^description:\s*(.+)$", text)
        result.append(
            {
                "name": path.parent.name,
                "description": matched.group(1).strip() if matched else "",
            }
        )
    return result


def read_skill(name: str) -> str:
    if not SKILL_NAME.fullmatch(name):
        raise ValueError("unknown Dataset Factory skill")
    path = skills_root() / name / "SKILL.md"
    if not path.is_file():
        raise ValueError("unknown Dataset Factory skill")
    return path.read_text(encoding="utf-8")
