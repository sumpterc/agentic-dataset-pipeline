from __future__ import annotations

import asyncio
import json
import os
import secrets
import tarfile
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Iterator
from urllib.parse import urlparse

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route

from .coordinator import RunCoordinator
from .credentials import names as credential_names
from .credentials import set_value as set_credential
from .mcp_server import mcp
from .store import RunStore, default_home
from .workflow import create_brief, stores


ASSETS = Path(__file__).with_name("web_assets")
COOKIE = "dataset_factory_session"
DOWNLOADS = {"audit", "corpus", "sft", "rights", "publish"}


def _token(home: Path) -> str:
    path = home / "ui-token"
    home.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    value = secrets.token_urlsafe(32)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    try:
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(value)
    except FileExistsError:
        value = path.read_text(encoding="utf-8").strip()
    return value


def _authorized(request: Request) -> bool:
    expected = request.app.state.ui_token
    actual = request.cookies.get(COOKIE, "")
    return bool(actual) and secrets.compare_digest(actual, expected)


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True
    parsed = urlparse(origin)
    return parsed.scheme in {"http", "https"} and parsed.hostname in {
        "127.0.0.1",
        "localhost",
        "::1",
    }


def _guard(request: Request, *, mutation: bool = False) -> Response | None:
    if not _authorized(request):
        return JSONResponse({"error": "open the dashboard using the generated session link"}, status_code=401)
    if mutation and (
        not _same_origin(request)
        or request.headers.get("x-dataset-factory") != "dashboard"
    ):
        return JSONResponse({"error": "request origin was rejected"}, status_code=403)
    return None


def _detail(store: RunStore) -> dict[str, object]:
    result: dict[str, object] = store.status()
    result["evidence"] = list(store.iter_evidence())
    result["agent_requests"] = store.agent_requests()
    if store.proposal_path.is_file():
        proposal = store.proposed_spec().to_dict()
        result["proposed_spec"] = proposal
        required: set[str] = set()

        def inspect(value: object) -> None:
            if isinstance(value, str) and value.startswith("env:"):
                required.add(value.split(":", 1)[1])
            elif isinstance(value, dict):
                for child in value.values():
                    inspect(child)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    inspect(child)

        inspect(proposal)
        available = credential_names(store.run_dir.parent.parent)
        result["credentials"] = [
            {"name": name, "available": name in available or bool(os.environ.get(name))}
            for name in sorted(required)
        ]
    artifacts = store.run_dir / "artifacts"
    result["downloads"] = {
        kind: (artifacts / kind).is_dir()
        for kind in sorted(DOWNLOADS)
    }
    return result


async def health(_: Request) -> Response:
    return JSONResponse({"ok": True, "service": "dataset-factory"})


async def establish_session(request: Request) -> Response:
    supplied = request.path_params["token"]
    if not secrets.compare_digest(supplied, request.app.state.ui_token):
        return Response("Invalid or expired dashboard link.", status_code=403)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        COOKIE,
        request.app.state.ui_token,
        httponly=True,
        samesite="strict",
        secure=False,
        max_age=7 * 24 * 60 * 60,
    )
    return response


async def index(request: Request) -> Response:
    denied = _guard(request)
    return denied or FileResponse(ASSETS / "index.html", media_type="text/html")


async def asset(request: Request) -> Response:
    denied = _guard(request)
    if denied:
        return denied
    name = request.path_params["name"]
    if name not in {"app.js", "style.css"}:
        return Response(status_code=404)
    media = "text/javascript" if name.endswith(".js") else "text/css"
    return FileResponse(ASSETS / name, media_type=media)


async def list_runs(request: Request) -> Response:
    denied = _guard(request)
    if denied:
        return denied
    return JSONResponse([store.status() for store in stores(request.app.state.home)])


async def new_run(request: Request) -> Response:
    denied = _guard(request, mutation=True)
    if denied:
        return denied
    try:
        body = await request.json()
        brief = body.get("brief", "")
        intended_uses = body.get("intended_uses") or None
        if intended_uses is not None and not isinstance(intended_uses, list):
            raise ValueError("intended_uses must be a list")
        store = create_brief(brief, intended_uses=intended_uses, home=request.app.state.home)
        return JSONResponse(_detail(store), status_code=201)
    except (ValueError, json.JSONDecodeError) as error:
        return JSONResponse({"error": str(error)}, status_code=400)


def _requested_store(request: Request) -> RunStore:
    return RunStore.open(request.path_params["run_id"], home=request.app.state.home)


async def run_detail(request: Request) -> Response:
    denied = _guard(request)
    if denied:
        return denied
    try:
        return JSONResponse(_detail(_requested_store(request)))
    except FileNotFoundError:
        return JSONResponse({"error": "run not found"}, status_code=404)


async def approve_run(request: Request) -> Response:
    denied = _guard(request, mutation=True)
    if denied:
        return denied
    try:
        store = _requested_store(request)
        store.approve()
        request.app.state.coordinator.submit(store.get_meta("run_id"))
        return JSONResponse(_detail(store))
    except FileNotFoundError:
        return JSONResponse({"error": "run or proposal not found"}, status_code=404)
    except (ValueError, PermissionError) as error:
        return JSONResponse({"error": str(error)}, status_code=409)


async def control_run(request: Request) -> Response:
    denied = _guard(request, mutation=True)
    if denied:
        return denied
    try:
        body = await request.json()
        store = _requested_store(request)
        action = str(body.get("action", ""))
        store.request_control(action, body.get("reason"))
        if action == "resume" and store.get_meta("approved_spec_sha256"):
            request.app.state.coordinator.submit(store.get_meta("run_id"))
        return JSONResponse(_detail(store))
    except FileNotFoundError:
        return JSONResponse({"error": "run not found"}, status_code=404)
    except (ValueError, json.JSONDecodeError) as error:
        return JSONResponse({"error": str(error)}, status_code=409)


async def save_credential(request: Request) -> Response:
    denied = _guard(request, mutation=True)
    if denied:
        return denied
    try:
        body = await request.json()
        name = str(body.get("name", ""))
        value = str(body.get("value", ""))
        set_credential(name, value or None, request.app.state.home)
        return JSONResponse({"name": name, "available": bool(value)})
    except (ValueError, json.JSONDecodeError) as error:
        return JSONResponse({"error": str(error)}, status_code=400)


async def events(request: Request) -> Response:
    denied = _guard(request)
    if denied:
        return denied
    run_id = request.query_params.get("run_id")

    async def stream() -> AsyncIterator[bytes]:
        previous = ""
        while True:
            if await request.is_disconnected():
                break
            try:
                payload: object
                if run_id:
                    payload = _detail(RunStore.open(run_id, home=request.app.state.home))
                else:
                    payload = [store.status() for store in stores(request.app.state.home)]
                encoded = json.dumps(payload, sort_keys=True, default=str)
                if encoded != previous:
                    yield f"event: status\ndata: {encoded}\n\n".encode()
                    previous = encoded
                else:
                    yield b": keepalive\n\n"
            except FileNotFoundError:
                yield b"event: error\ndata: {\"error\":\"run not found\"}\n\n"
                break
            await asyncio.sleep(1)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _tar_stream(directory: Path, arcname: str) -> Iterator[bytes]:
    read_fd, write_fd = os.pipe()

    def write_archive() -> None:
        try:
            with os.fdopen(write_fd, "wb") as output:
                with tarfile.open(fileobj=output, mode="w|gz") as archive:
                    archive.add(directory, arcname=arcname, recursive=True)
        except (BrokenPipeError, OSError):
            pass

    threading.Thread(target=write_archive, daemon=True).start()
    with os.fdopen(read_fd, "rb") as source:
        while chunk := source.read(1024 * 1024):
            yield chunk


async def download_artifact(request: Request) -> Response:
    denied = _guard(request)
    if denied:
        return denied
    kind = request.path_params["kind"]
    if kind not in DOWNLOADS:
        return JSONResponse({"error": "unknown artifact"}, status_code=404)
    try:
        store = _requested_store(request)
        directory = store.run_dir / "artifacts" / kind
        if not directory.is_dir():
            raise FileNotFoundError
        filename = f"{store.get_meta('run_id')}-{kind}.tar.gz"
        return StreamingResponse(
            _tar_stream(directory, kind),
            media_type="application/gzip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except FileNotFoundError:
        return JSONResponse({"error": "artifact is not ready"}, status_code=404)


def create_app(home: Path | None = None) -> Starlette:
    run_home = home or default_home()
    worker = RunCoordinator(run_home)

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        worker.start()
        async with mcp.session_manager.run():
            yield

    routes = [
        Route("/healthz", health),
        Route("/session/{token:str}", establish_session),
        Route("/", index),
        Route("/assets/{name:str}", asset),
        Route("/api/runs", list_runs, methods=["GET"]),
        Route("/api/runs", new_run, methods=["POST"]),
        Route("/api/runs/{run_id:str}", run_detail, methods=["GET"]),
        Route("/api/runs/{run_id:str}/approve", approve_run, methods=["POST"]),
        Route("/api/runs/{run_id:str}/control", control_run, methods=["POST"]),
        Route("/api/credentials", save_credential, methods=["POST"]),
        Route("/api/runs/{run_id:str}/artifacts/{kind:str}", download_artifact),
        Route("/api/events", events),
        Mount("/", app=mcp.streamable_http_app()),
    ]
    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        middleware=[Middleware(GZipMiddleware, minimum_size=1000)],
    )
    app.state.home = run_home
    app.state.ui_token = _token(run_home)
    app.state.coordinator = worker
    return app
