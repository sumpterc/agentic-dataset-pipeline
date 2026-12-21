from __future__ import annotations

import mimetypes
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from collections import deque
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable

from .contracts import AcquiredObject, SourceAdapter
from .credentials import get as get_credential
from .hashing import file_sha256, sha256_text
from .models import SourceCandidate
from .plugins import source_adapters


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def media_type(path: Path, header: str | None = None) -> str:
    if header:
        return header.split(";", 1)[0].strip().lower()
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def persist_blob(source_path: Path, raw_dir: Path) -> tuple[Path, str, int]:
    digest = file_sha256(source_path)
    target = raw_dir / "blobs" / digest[:2] / digest
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        temporary = target.with_name(f".{target.name}.tmp")
        shutil.copyfile(source_path, temporary)
        temporary.replace(target)
    return target, digest, source_path.stat().st_size


def _source_headers(source: SourceCandidate) -> dict[str, str]:
    headers = {"User-Agent": "dataset-factory/0.2 (+auditable dataset builder)"}
    for key, value in dict(source.options.get("headers") or {}).items():
        if isinstance(value, str) and value.startswith("env:"):
            env_name = value.split(":", 1)[1]
            credential = get_credential(env_name)
            if not credential:
                raise RuntimeError(f"missing source credential environment variable: {env_name}")
            headers[str(key)] = credential
        else:
            headers[str(key)] = str(value)
    return headers


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.values: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() not in {"a", "link"}:
            return
        for key, value in attrs:
            if key.lower() == "href" and value:
                self.values.append(value)


def _normalized_crawl_url(base: str, value: str, *, allow_query: bool) -> str | None:
    joined = urllib.parse.urljoin(base, value)
    parsed = urllib.parse.urlsplit(joined)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username or parsed.password:
        return None
    query = parsed.query if allow_query else ""
    return urllib.parse.urlunsplit(
        (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or "/", query, "")
    )


def _allowed_domain(
    hostname: str,
    allowed_domains: set[str] | None,
    *,
    include_subdomains: bool,
) -> bool:
    if allowed_domains is None:
        return True
    host = hostname.lower().rstrip(".")
    return any(
        host == domain or (include_subdomains and host.endswith(f".{domain}"))
        for domain in allowed_domains
    )


def _assert_public_http_url(
    url: str,
    *,
    allowed_domains: set[str] | None = None,
    include_subdomains: bool = False,
) -> None:
    """Reject non-HTTP, credentialed, unresolved, and non-public network targets."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("network sources require an HTTP(S) URL")
    if parsed.username or parsed.password:
        raise ValueError("credentials are not allowed in source URLs")
    hostname = parsed.hostname.lower().rstrip(".")
    if not _allowed_domain(
        hostname, allowed_domains, include_subdomains=include_subdomains
    ):
        raise ValueError(f"network target is outside the approved domains: {hostname}")
    try:
        port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    except ValueError as error:
        raise ValueError("network source has an invalid port") from error
    try:
        literal = ipaddress.ip_address(hostname)
        addresses = {literal}
    except ValueError:
        try:
            answers = socket.getaddrinfo(
                hostname,
                port,
                family=socket.AF_UNSPEC,
                type=socket.SOCK_STREAM,
            )
        except socket.gaierror as error:
            raise ValueError(f"network source hostname did not resolve: {hostname}") from error
        addresses = {ipaddress.ip_address(answer[4][0]) for answer in answers}
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError(f"network source resolves to a non-public address: {hostname}")


class _PublicRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(
        self,
        allowed_domains: set[str] | None,
        include_subdomains: bool,
    ) -> None:
        super().__init__()
        self.allowed_domains = allowed_domains
        self.include_subdomains = include_subdomains

    def redirect_request(self, request, file_pointer, code, message, headers, new_url):
        _assert_public_http_url(
            new_url,
            allowed_domains=self.allowed_domains,
            include_subdomains=self.include_subdomains,
        )
        return super().redirect_request(
            request, file_pointer, code, message, headers, new_url
        )


def _open_public_http(
    request: urllib.request.Request,
    *,
    timeout: int,
    allowed_domains: set[str] | None = None,
    include_subdomains: bool = False,
):
    _assert_public_http_url(
        request.full_url,
        allowed_domains=allowed_domains,
        include_subdomains=include_subdomains,
    )
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _PublicRedirectHandler(allowed_domains, include_subdomains),
    )
    return opener.open(request, timeout=timeout)


class LocalPathAdapter:
    name = "local-path"

    def match(self, source: SourceCandidate) -> float:
        if source.source_kind in {"file", "directory"}:
            return 1.0
        parsed = urllib.parse.urlparse(source.uri)
        if parsed.scheme == "file":
            return 1.0
        if parsed.scheme:
            return 0.0
        return 0.9

    def acquire(self, source: SourceCandidate, raw_dir: Path) -> Iterable[AcquiredObject]:
        parsed = urllib.parse.urlparse(source.uri)
        path = Path(urllib.request.url2pathname(parsed.path)) if parsed.scheme == "file" else Path(source.uri)
        path = path.expanduser().resolve()
        if not path.exists():
            raise FileNotFoundError(path)
        files = [path] if path.is_file() else sorted(item for item in path.rglob("*") if item.is_file())
        root = path.parent if path.is_file() else path
        for item in files:
            blob, digest, size = persist_blob(item, raw_dir)
            relative = item.relative_to(root).as_posix()
            uri = item.as_uri()
            group = source.group_key or (relative.split("/", 1)[0] if "/" in relative else uri)
            yield AcquiredObject(
                source_id=f"src-{sha256_text(uri)[:20]}",
                source_uri=uri,
                local_path=blob,
                raw_sha256=digest,
                size_bytes=size,
                media_type=media_type(item),
                retrieved_at=utc_now(),
                group_key=group,
                rights_status=source.rights.status,
                license=source.rights.license,
                metadata={
                    "original_path": str(item),
                    "source_root": str(root),
                    "relative_path": relative,
                    "field_mapping": dict(source.options.get("field_mapping") or {}),
                },
            )


class HttpAdapter:
    name = "http"

    def match(self, source: SourceCandidate) -> float:
        if source.source_kind in {"http", "api"}:
            return 1.0
        return 0.8 if urllib.parse.urlparse(source.uri).scheme in {"http", "https"} else 0.0

    def acquire(self, source: SourceCandidate, raw_dir: Path) -> Iterable[AcquiredObject]:
        maximum = int(source.options.get("max_bytes", 128 * 1024 * 1024))
        timeout = int(source.options.get("timeout", 120))
        if maximum <= 0:
            raise ValueError("HTTP max_bytes must be positive")
        if not 1 <= timeout <= 600:
            raise ValueError("HTTP timeout must be between 1 and 600 seconds")
        delay = float(source.options.get("request_delay_seconds", 0))
        if not 0 <= delay <= 60:
            raise ValueError("HTTP request_delay_seconds must be between 0 and 60")
        configured_domains = source.options.get("allowed_domains")
        if configured_domains is not None and not isinstance(configured_domains, list):
            raise ValueError("HTTP allowed_domains must be a list")
        allowed_domains = (
            {
                str(value).lower().strip().rstrip(".")
                for value in configured_domains
                if str(value).strip()
            }
            if configured_domains is not None
            else None
        )
        if allowed_domains == set():
            raise ValueError("HTTP allowed_domains cannot be empty")
        include_subdomains = bool(source.options.get("include_subdomains", False))
        headers = _source_headers(source)
        if delay:
            time.sleep(delay)
        request = urllib.request.Request(source.uri, headers=headers)
        opened = None
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                opened = _open_public_http(
                    request,
                    timeout=timeout,
                    allowed_domains=allowed_domains,
                    include_subdomains=include_subdomains,
                )
                break
            except urllib.error.HTTPError as error:
                if error.code in {404, 410}:
                    # Bulk corpora may reference withdrawn or removed documents;
                    # skip them instead of failing the entire run. Missing
                    # sources remain visible as a spec-to-objects diff.
                    return
                if error.code >= 500 or error.code == 429:
                    last_error = error  # transient: retry below
                else:
                    raise
            except (urllib.error.URLError, TimeoutError) as error:
                last_error = error  # transient network fault: retry below
            if attempt < 2:
                time.sleep(10 * (attempt + 1))
        if opened is None:
            assert last_error is not None
            raise last_error
        with opened as response:
            final_url = response.geturl()
            _assert_public_http_url(
                final_url,
                allowed_domains=allowed_domains,
                include_subdomains=include_subdomains,
            )
            body = response.read(maximum + 1)
            header_type = response.headers.get("Content-Type")
        if len(body) > maximum:
            raise RuntimeError(f"source exceeds max_bytes={maximum}: {source.uri}")
        digest = hashlib.sha256(body).hexdigest()
        target = raw_dir / "blobs" / digest[:2] / digest
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            temporary = target.with_name(f".{target.name}.{threading.get_ident()}.tmp")
            temporary.write_bytes(body)
            temporary.replace(target)
        parsed = urllib.parse.urlparse(final_url)
        filename = Path(parsed.path).name or "response"
        yield AcquiredObject(
            source_id=f"src-{sha256_text(final_url)[:20]}",
            source_uri=final_url,
            local_path=target,
            raw_sha256=digest,
            size_bytes=len(body),
            media_type=media_type(Path(filename), header_type),
            retrieved_at=utc_now(),
            group_key=source.group_key or f"{parsed.scheme}://{parsed.netloc}",
            rights_status=source.rights.status,
            license=source.rights.license,
            metadata={
                "filename": filename,
                "requested_uri": source.uri,
                "field_mapping": dict(source.options.get("field_mapping") or {}),
            },
        )


class DocumentationServiceAdapter:
    """Fetch manuals from a HAL+JSON documentation-service API.

    Many vendor doc portals are React SPAs behind TLS-fingerprint bot
    detection, so plain urllib gets 403 and crawls get only a JS shell.
    The underlying documentation-service API (reachable with a
    Chrome-impersonated TLS fingerprint) exposes each manual as a single
    static PDF under ``_links.resources``; this adapter resolves that
    PDF and downloads it.

    Options: ``base_url`` (default: documentation-service.arm.com),
    ``path_segment`` (default: "documentation"),
    ``resource_extension`` (default: "pdf").
    Legacy kind "arm-docs" is accepted as an alias.
    """

    name = "documentation-service"

    def match(self, source: SourceCandidate) -> float:
        return 1.0 if source.source_kind in {"documentation-service", "arm-docs"} else 0.0

    @staticmethod
    def _get(url: str, timeout: int):
        try:
            from curl_cffi import requests as _creq
        except ImportError as error:
            raise RuntimeError(
                "documentation-service sources require curl_cffi "
                "(pip install 'dataset-factory[impersonate]')"
            ) from error
        return _creq.get(url, impersonate="chrome", timeout=timeout)

    def acquire(self, source: SourceCandidate, raw_dir: Path) -> Iterable[AcquiredObject]:
        parsed = urllib.parse.urlsplit(source.uri)
        parts = [part for part in parsed.path.split("/") if part]
        path_segment = str(source.options.get("path_segment", "documentation"))
        if len(parts) < 2 or parts[0] != path_segment:
            raise ValueError(
                f"documentation-service source requires a /{path_segment}/ URI: {source.uri}"
            )
        doc_id = parts[1]
        base_url = str(source.options.get("base_url", "https://documentation-service.arm.com"))
        extension = str(source.options.get("resource_extension", "pdf"))
        timeout = int(source.options.get("timeout", 120))
        maximum = int(source.options.get("max_bytes", 512 * 1024 * 1024))
        if maximum <= 0:
            raise ValueError("documentation-service max_bytes must be positive")

        def fetch(url: str) -> bytes:
            last_error: Exception | None = None
            for attempt in range(3):
                response = self._get(url, timeout)
                if response.status_code == 200:
                    return response.content
                if response.status_code in {404, 410}:
                    raise RuntimeError(f"documentation-service resource not found: {url}")
                if response.status_code >= 500 or response.status_code == 429:
                    last_error = RuntimeError(
                        f"documentation-service HTTP {response.status_code} for {url}"
                    )
                else:
                    raise RuntimeError(f"documentation-service HTTP {response.status_code} for {url}")
                if attempt < 2:
                    time.sleep(10 * (attempt + 1))
            assert last_error is not None
            raise last_error

        root = json.loads(fetch(source.uri).decode("utf-8", "replace"))
        resources = root.get("_links", {}).get("resources", [])
        pdfs = [entry for entry in resources if entry.get("extension") == extension]
        if not pdfs:
            raise RuntimeError(f"no {extension} resource found for documentation-service document {doc_id}")
        pdf_href = pdfs[0]["href"]
        if not pdf_href.startswith("http"):
            pdf_href = urllib.parse.urljoin(base_url + "/", pdf_href)
        body = fetch(pdf_href)
        if len(body) > maximum:
            raise RuntimeError(f"documentation-service resource exceeds max_bytes={maximum}: {pdf_href}")
        digest = hashlib.sha256(body).hexdigest()
        target = raw_dir / "blobs" / digest[:2] / digest
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            temporary = target.with_name(f".{target.name}.{threading.get_ident()}.tmp")
            temporary.write_bytes(body)
            temporary.replace(target)
        filename = Path(urllib.parse.urlsplit(pdfs[0].get("name", "")).path).name or f"{doc_id}.{extension}"
        yield AcquiredObject(
            source_id=f"src-{sha256_text(pdf_href)[:20]}",
            source_uri=pdf_href,
            local_path=target,
            raw_sha256=digest,
            size_bytes=len(body),
            media_type=media_type(Path(filename), None),
            retrieved_at=utc_now(),
            group_key=source.group_key or f"documentation-service:{doc_id}",
            rights_status=source.rights.status,
            license=source.rights.license,
            metadata={
                "filename": filename,
                "requested_uri": source.uri,
                "doc_id": doc_id,
                "doc_title": root.get("title"),
                "doc_version": root.get("versionLabel"),
            },
        )


class CrawlAdapter:
    name = "bounded-web-crawl"

    def match(self, source: SourceCandidate) -> float:
        return 1.0 if source.source_kind == "crawl" else 0.0

    def acquire(self, source: SourceCandidate, raw_dir: Path) -> Iterable[AcquiredObject]:
        parsed_seed = urllib.parse.urlsplit(source.uri)
        if parsed_seed.scheme.lower() not in {"http", "https"} or not parsed_seed.hostname:
            raise ValueError("crawl source requires an HTTP(S) seed URI")
        options = source.options
        max_pages = int(options.get("max_pages", 500))
        max_depth = int(options.get("max_depth", 3))
        max_bytes = int(options.get("max_bytes", 8 * 1024 * 1024))
        max_total_bytes = int(options.get("max_total_bytes", 512 * 1024 * 1024))
        timeout = int(options.get("timeout", 60))
        delay = float(options.get("request_delay_seconds", 0.25))
        if not 1 <= max_pages <= 100_000:
            raise ValueError("crawl max_pages must be between 1 and 100000")
        if not 0 <= max_depth <= 20:
            raise ValueError("crawl max_depth must be between 0 and 20")
        if max_bytes <= 0 or max_total_bytes <= 0:
            raise ValueError("crawl byte limits must be positive")
        if not 1 <= timeout <= 600:
            raise ValueError("crawl timeout must be between 1 and 600 seconds")
        if not 0 <= delay <= 60:
            raise ValueError("crawl request_delay_seconds must be between 0 and 60")
        if options.get("respect_robots", True) is not True:
            raise ValueError("crawl robots enforcement cannot be disabled")
        if options.get("robots_fail_closed", True) is not True:
            raise ValueError("crawl robots failures must fail closed")

        configured_domains = options.get("allowed_domains")
        if configured_domains is not None and not isinstance(configured_domains, list):
            raise ValueError("crawl allowed_domains must be a list")
        configured_includes = options.get("include_patterns")
        configured_excludes = options.get("exclude_patterns")
        if configured_includes is not None and not isinstance(configured_includes, list):
            raise ValueError("crawl include_patterns must be a list")
        if configured_excludes is not None and not isinstance(configured_excludes, list):
            raise ValueError("crawl exclude_patterns must be a list")
        allowed_domains = {
            str(value).lower().strip(".")
            for value in configured_domains or [parsed_seed.hostname]
            if str(value).strip()
        }
        if not allowed_domains:
            raise ValueError("crawl allowed_domains cannot be empty")
        include_subdomains = bool(options.get("include_subdomains", False))
        allow_query = bool(options.get("allow_query", False))
        includes = [re.compile(str(value)) for value in configured_includes or []]
        excludes = [re.compile(str(value)) for value in configured_excludes or []]
        headers = _source_headers(source)
        user_agent = headers["User-Agent"]
        robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

        def allowed_host(url: str) -> bool:
            host = (urllib.parse.urlsplit(url).hostname or "").lower().strip(".")
            return any(
                host == domain or (include_subdomains and host.endswith(f".{domain}"))
                for domain in allowed_domains
            )

        def selected(url: str) -> bool:
            return (
                allowed_host(url)
                and not any(pattern.search(url) for pattern in excludes)
                and (not includes or any(pattern.search(url) for pattern in includes))
            )

        def robots_allowed(url: str) -> bool:
            parsed = urllib.parse.urlsplit(url)
            origin = f"{parsed.scheme}://{parsed.netloc}"
            if origin not in robots:
                parser = urllib.robotparser.RobotFileParser()
                robots_url = f"{origin}/robots.txt"
                parser.set_url(robots_url)
                try:
                    request = urllib.request.Request(robots_url, headers=headers)
                    with _open_public_http(
                        request,
                        timeout=timeout,
                        allowed_domains=allowed_domains,
                        include_subdomains=include_subdomains,
                    ) as response:
                        body = response.read(1024 * 1024 + 1)
                    if len(body) > 1024 * 1024:
                        raise RuntimeError("robots.txt exceeds 1 MiB")
                    parser.parse(body.decode("utf-8", errors="replace").splitlines())
                    robots[origin] = parser
                except urllib.error.HTTPError as error:
                    if error.code in {404, 410}:
                        parser.parse([])
                        robots[origin] = parser
                    else:
                        robots[origin] = None
                except (OSError, RuntimeError, ValueError):
                    robots[origin] = None
            parser = robots[origin]
            return bool(parser and parser.can_fetch(user_agent, url))

        seed = _normalized_crawl_url(source.uri, source.uri, allow_query=allow_query)
        if seed is None or not selected(seed):
            raise ValueError("crawl seed is outside its allowed URL policy")
        pending: deque[tuple[str, int, str | None]] = deque([(seed, 0, None)])
        queued = {seed}
        fetched: set[str] = set()
        total_bytes = 0
        while pending and len(fetched) < max_pages:
            url, depth, discovered_from = pending.popleft()
            if url in fetched or not selected(url) or not robots_allowed(url):
                continue
            if fetched and delay:
                time.sleep(delay)
            request = urllib.request.Request(url, headers=headers)
            try:
                with _open_public_http(
                    request,
                    timeout=timeout,
                    allowed_domains=allowed_domains,
                    include_subdomains=include_subdomains,
                ) as response:
                    final_url = _normalized_crawl_url(
                        url, response.geturl(), allow_query=allow_query
                    )
                    if final_url is not None:
                        _assert_public_http_url(
                            final_url,
                            allowed_domains=allowed_domains,
                            include_subdomains=include_subdomains,
                        )
                    body = response.read(max_bytes + 1)
                    header_type = response.headers.get("Content-Type")
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ValueError):
                # ValueError covers policy rejections (redirect outside the
                # approved domains, non-public resolution): skip the page
                # fail-safe without ever fetching a disallowed target.
                continue
            if final_url is None or not selected(final_url):
                continue
            if len(body) > max_bytes:
                continue
            if total_bytes + len(body) > max_total_bytes:
                break
            fetched.add(url)
            fetched.add(final_url)
            total_bytes += len(body)
            digest = hashlib.sha256(body).hexdigest()
            target = raw_dir / "blobs" / digest[:2] / digest
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                temporary = target.with_name(f".{target.name}.tmp")
                temporary.write_bytes(body)
                temporary.replace(target)
            parsed = urllib.parse.urlsplit(final_url)
            filename = Path(parsed.path).name or "index.html"
            content_type = media_type(Path(filename), header_type)
            yield AcquiredObject(
                source_id=f"src-{sha256_text(final_url)[:20]}",
                source_uri=final_url,
                local_path=target,
                raw_sha256=digest,
                size_bytes=len(body),
                media_type=content_type,
                retrieved_at=utc_now(),
                group_key=source.group_key or f"{parsed.scheme}://{parsed.netloc}",
                rights_status=source.rights.status,
                license=source.rights.license,
                metadata={
                    "filename": filename,
                    "relative_path": parsed.path.lstrip("/") or "index.html",
                    "crawl_seed": seed,
                    "crawl_depth": depth,
                    "discovered_from": discovered_from,
                    "field_mapping": dict(options.get("field_mapping") or {}),
                },
            )
            crawlable_type = content_type in {
                "text/html",
                "application/xhtml+xml",
                "application/xml",
                "text/xml",
            }
            if depth >= max_depth or not crawlable_type:
                continue
            decoded = body.decode("utf-8", errors="replace")
            link_values: list[str] = []
            if content_type in {"application/xml", "text/xml"}:
                try:
                    root = ET.fromstring(decoded)
                    link_values = [
                        str(element.text).strip()
                        for element in root.iter()
                        if element.tag.rsplit("}", 1)[-1].lower() == "loc"
                        and element.text
                        and str(element.text).strip()
                    ]
                except ET.ParseError:
                    link_values = []
            else:
                parser = _Links()
                parser.feed(decoded)
                link_values = parser.values
            discovered = set()
            for value in link_values:
                candidate = _normalized_crawl_url(final_url, value, allow_query=allow_query)
                if candidate and candidate not in queued and selected(candidate):
                    discovered.add(candidate)
            for candidate in sorted(discovered):
                queued.add(candidate)
                pending.append((candidate, depth + 1, final_url))


class GitAdapter:
    name = "git"

    def match(self, source: SourceCandidate) -> float:
        if source.source_kind == "git":
            return 1.0
        uri = source.uri.removesuffix("/")
        return 0.95 if uri.endswith(".git") else 0.0

    def acquire(self, source: SourceCandidate, raw_dir: Path) -> Iterable[AcquiredObject]:
        parsed = urllib.parse.urlsplit(source.uri)
        if parsed.scheme.lower() != "https":
            raise ValueError("Git sources require a public HTTPS URL")
        _assert_public_http_url(source.uri)
        work = raw_dir / "work" / f"git-{sha256_text(source.uri)[:20]}"
        if work.exists():
            shutil.rmtree(work)
        work.parent.mkdir(parents=True, exist_ok=True)
        timeout = int(source.options.get("timeout", 900))
        environment = {
            **os.environ,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
        }
        try:
            command = [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "protocol.allow=never",
                "-c",
                "protocol.https.allow=always",
                "-c",
                "http.followRedirects=false",
                "clone",
                "--depth",
                "1",
                "--no-tags",
                "--filter=blob:none",
            ]
            revision = source.options.get("revision")
            if revision:
                command.extend(["--branch", str(revision), "--single-branch"])
            command.extend([source.uri, str(work)])
            subprocess.run(
                command,
                check=True,
                timeout=timeout,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            commit = subprocess.run(
                ["git", "-C", str(work), "rev-parse", "HEAD"],
                check=True,
                timeout=30,
                env=environment,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ).stdout.strip()
            files = sorted(
                path for path in work.rglob("*") if path.is_file() and ".git" not in path.parts
            )
            group = source.group_key or source.uri
            for path in files:
                blob, digest, size = persist_blob(path, raw_dir)
                relative = path.relative_to(work).as_posix()
                yield AcquiredObject(
                    source_id=f"src-{sha256_text(source.uri + '@' + commit)[:20]}",
                    source_uri=f"{source.uri}@{commit}",
                    local_path=blob,
                    raw_sha256=digest,
                    size_bytes=size,
                    media_type=media_type(path),
                    retrieved_at=utc_now(),
                    group_key=group,
                    rights_status=source.rights.status,
                    license=source.rights.license,
                    metadata={
                        "original_path": str(path),
                        "source_root": str(work),
                        "relative_path": relative,
                        "repository": source.uri,
                        "commit": commit,
                        "field_mapping": dict(source.options.get("field_mapping") or {}),
                    },
                )
        finally:
            shutil.rmtree(work, ignore_errors=True)


class AdapterRegistry:
    def __init__(self, adapters: list[SourceAdapter] | None = None):
        self.adapters = adapters or [
            LocalPathAdapter(), GitAdapter(), CrawlAdapter(), HttpAdapter(), DocumentationServiceAdapter(), *source_adapters()
        ]

    def resolve(self, source: SourceCandidate) -> SourceAdapter:
        scores = sorted(
            ((adapter.match(source), adapter) for adapter in self.adapters),
            key=lambda item: (-item[0], item[1].name),
        )
        if not scores or scores[0][0] <= 0:
            raise ValueError(f"no source adapter for {source.uri}")
        if len(scores) > 1 and scores[0][0] == scores[1][0]:
            raise ValueError(
                f"ambiguous source routing for {source.uri}: {scores[0][1].name}, {scores[1][1].name}"
            )
        return scores[0][1]
