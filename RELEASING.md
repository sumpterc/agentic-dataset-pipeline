# Releasing Dataset Factory

1. Set the same semantic version in `pyproject.toml`, `dataset_factory/__init__.py`, and `docker-compose.yml`.
2. Refresh and review the dependency artifacts:

   ```bash
   uv lock
   uv export --frozen --no-dev --extra mcp --extra pdf --no-emit-project --format requirements-txt --output-file requirements.lock
   uv pip compile requirements-build.in --generate-hashes --output-file requirements-build.lock
   ```

3. Run release verification:

   ```bash
   uv sync --frozen --extra dev --extra mcp --extra pdf
   uv run --frozen python -m pytest
   uv build --wheel
   docker compose config --quiet
   docker compose build --pull
   docker compose up --detach --force-recreate --wait
   curl --fail http://127.0.0.1:8765/healthz
   ```

4. Confirm the wheel contains the five generic skills and contains no domain-specific plugin modules.
5. Review `git status`, commit the exact release state, create an annotated `vX.Y.Z` tag, and publish only after the remote destination is explicitly approved.

