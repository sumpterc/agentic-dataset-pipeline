from __future__ import annotations

import tomllib
from pathlib import Path

import dataset_factory


ROOT = Path(__file__).resolve().parent.parent


def test_release_version_is_consistent():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = project["project"]["version"]
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert dataset_factory.__version__ == version
    assert f"image: dataset-factory:{version}" in compose


def test_container_build_uses_immutable_and_hashed_inputs():
    dockerfile = (ROOT / "Dockerfile.dataset-factory").read_text(encoding="utf-8")
    assert "python:3.13-slim@sha256:" in dockerfile
    assert "--require-hashes -r /app/requirements.lock" in dockerfile
    assert "--require-hashes -r requirements-build.lock" in dockerfile
    assert (ROOT / "uv.lock").is_file()

