from __future__ import annotations

import json
import multiprocessing
import os
import re
import shutil
import tempfile
import threading
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Iterable

import pyarrow as pa
import pyarrow.parquet as pq

from .adapters import AdapterRegistry
from .contracts import AcquiredObject, CandidateOracle, DuplicateClusterer, Transformer, Validator
from .extractors import extract
from .hashing import canonical_json, directory_sha256, file_sha256, object_sha256, sha256_text, write_json_atomic
from .models import DatasetSpec, utc_now
from .plugins import duplicate_clusterers as installed_duplicate_clusterers
from .plugins import candidate_oracles as installed_candidate_oracles
from .plugins import transformers as installed_transformers
from .plugins import validators as installed_validators
from .quality import classify_record
from .schema import CHATML_SCHEMA, RECORD_SCHEMA, SFT_SCHEMA
from .store import RunStore


class BudgetExceeded(RuntimeError):
    pass


class RunPaused(RuntimeError):
    pass


class RunCancelled(RuntimeError):
    pass


def _jsonl(path: Path) -> Iterable[dict[str, Any]]:
    if not path.is_file():
        return
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield json.loads(line)


def _append_jsonl(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(canonical_json(value) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _directory_bytes(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob("*") if item.is_file())


def _check_budget(spec: DatasetSpec, run_dir: Path) -> None:
    budget = spec.budget
    if budget.minimum_free_gib is not None:
        free = shutil.disk_usage(run_dir).free / (1024**3)
        if free < budget.minimum_free_gib:
            raise BudgetExceeded(
                f"free disk {free:.2f} GiB is below minimum {budget.minimum_free_gib:.2f} GiB"
            )
    if budget.maximum_scratch_gib is not None:
        used = _directory_bytes(run_dir) / (1024**3)
        if used > budget.maximum_scratch_gib:
            raise BudgetExceeded(
                f"run uses {used:.2f} GiB, above maximum {budget.maximum_scratch_gib:.2f} GiB"
            )


def _clean_temporary_files(run_dir: Path) -> int:
    removed = 0
    for path in run_dir.rglob(".*.tmp"):
        if path.is_file():
            path.unlink()
            removed += 1
    return removed


def _write_checksums(directory: Path) -> None:
    files = sorted(
        path
        for path in directory.rglob("*")
        if path.is_file() and path.name not in {"SHA256SUMS", "stage-manifest.json"}
    )
    body = "".join(f"{file_sha256(path)}  {path.relative_to(directory).as_posix()}\n" for path in files)
    (directory / "SHA256SUMS").write_text(body, encoding="utf-8")


def _prune_unreferenced_blobs(directory: Path, object_logs: Iterable[Path]) -> int:
    referenced = {
        row["blob"]
        for log in object_logs
        for row in _jsonl(log)
        if row.get("blob")
    }
    removed = 0
    blob_root = directory / "blobs"
    if blob_root.is_dir():
        for blob in blob_root.rglob("*"):
            if blob.is_file() and blob.relative_to(directory).as_posix() not in referenced:
                blob.unlink()
                removed += 1
        for child in sorted((path for path in blob_root.rglob("*") if path.is_dir()), reverse=True):
            try:
                child.rmdir()
            except OSError:
                pass
    return removed


def _arrow_record(record: dict[str, Any]) -> dict[str, Any]:
    values = dict(record)
    values["metadata_json"] = canonical_json(values.pop("metadata", {}))
    defaults: dict[str, Any] = {
        "event_time": None,
        "published_at": None,
        "license": None,
        "status": "pending",
        "exclusion_reasons": [],
        "sensitive_flags": [],
        "untrusted_instruction_flags": [],
        "generated_signals": [],
        "split": "pending",
        "split_bucket": -1,
        "duplicate_of": None,
    }
    for field in RECORD_SCHEMA:
        values.setdefault(field.name, defaults.get(field.name))
    return {field.name: values[field.name] for field in RECORD_SCHEMA}


def _write_records(path: Path, records: Iterable[dict[str, Any]]) -> int:
    rows = [_arrow_record(row) for row in records]
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pylist(rows, schema=RECORD_SCHEMA)
    pq.write_table(table, path, compression="zstd", use_dictionary=True)
    return len(rows)


def _write_partitioned_records(
    path: Path,
    records: Iterable[dict[str, Any]],
    *,
    partition_field: str,
) -> int:
    """Write a Hive-partitioned file without duplicating its partition key in Parquet."""
    rows = [_arrow_record(row) for row in records]
    path.parent.mkdir(parents=True, exist_ok=True)
    schema = pa.schema(
        field for field in RECORD_SCHEMA if field.name != partition_field
    )
    table = pa.Table.from_pylist(rows, schema=schema)
    pq.write_table(table, path, compression="zstd", use_dictionary=True)
    return len(rows)


def _read_records(path: Path) -> list[dict[str, Any]]:
    rows = pq.read_table(path, schema=RECORD_SCHEMA).to_pylist()
    for row in rows:
        row["metadata"] = json.loads(row.pop("metadata_json") or "{}")
    return rows


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * fraction)))
    return ordered[index]


def _chatml_example(example: dict[str, Any]) -> dict[str, Any]:
    messages = []
    if example["system_prompt"].strip():
        messages.append({"role": "system", "content": example["system_prompt"]})
    user_content = example["instruction"]
    if example["input"]:
        user_content = f"{user_content}\n\n{example['input']}"
    messages.extend(
        [
            {"role": "user", "content": user_content},
            {"role": "assistant", "content": example["output"]},
        ]
    )
    return {
        "example_id": example["example_id"],
        "split": example["split"],
        "messages": messages,
        "recipe": example["recipe"],
        "evidence_record_ids": example["evidence_record_ids"],
        "generator_metadata_json": example["generator_metadata_json"],
    }


def _balance_capability_examples(
    examples: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    ordinary: list[dict[str, Any]] = []
    capabilities: dict[str, list[dict[str, Any]]] = defaultdict(list)
    seen: set[tuple[str, str, str]] = set()
    for example in sorted(examples, key=lambda row: row["example_id"]):
        metadata = json.loads(example["generator_metadata_json"] or "{}")
        if metadata.get("view") != "capability":
            ordinary.append(example)
            continue
        group = str(
            metadata.get("capability_group")
            or metadata.get("capability_id")
            or "ungrouped"
        )
        key = (group, example["instruction"], example["output"])
        if key in seen:
            continue
        seen.add(key)
        capabilities[group].append(example)
    for group in sorted(capabilities):
        ordinary.extend(capabilities[group][:limit])
    return sorted(ordinary, key=lambda row: row["example_id"])


def _extract_rows(task: tuple[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Extract records for a chunk of acquire-stage object rows.

    Top-level so ProcessPoolExecutor can pickle it. Returns records in
    input row order, identical to sequential extraction.
    """
    source_dir = Path(task[0])
    records: list[dict[str, Any]] = []
    for row in task[1]:
        item = AcquiredObject(
            source_id=row["source_id"],
            source_uri=row["source_uri"],
            local_path=source_dir / row["blob"],
            raw_sha256=row["raw_sha256"],
            size_bytes=row["size_bytes"],
            media_type=row["media_type"],
            retrieved_at=row["retrieved_at"],
            group_key=row["group_key"],
            rights_status=row["rights_status"],
            license=row.get("license"),
            metadata=row.get("metadata") or {},
        )
        records.extend(extract(item, row.get("payload_type") or "auto"))
    return records


class PipelineRunner:
    def __init__(
        self,
        store: RunStore,
        adapters: AdapterRegistry | None = None,
        validators: list[Validator] | None = None,
        transformers: list[Transformer] | None = None,
        duplicate_clusterers: list[DuplicateClusterer] | None = None,
        candidate_oracles: list[CandidateOracle] | None = None,
    ):
        self.store = store
        self.spec = store.approved_spec()
        self.artifacts = store.run_dir / "artifacts"
        self.artifacts.mkdir(exist_ok=True)
        self.adapters = adapters or AdapterRegistry()
        self.validators = installed_validators() if validators is None else validators
        self.transformers = (
            installed_transformers() if transformers is None else transformers
        )
        self.duplicate_clusterers = (
            installed_duplicate_clusterers()
            if duplicate_clusterers is None
            else duplicate_clusterers
        )
        self.candidate_oracles = (
            installed_candidate_oracles()
            if candidate_oracles is None
            else candidate_oracles
        )

    def _enforce_control(self) -> None:
        state = self.store.get_meta("control_state", "running")
        if state in {"pause_requested", "paused"}:
            self.store.acknowledge_control("paused")
            raise RunPaused("run paused at a safe checkpoint")
        if state in {"cancel_requested", "cancelled"}:
            self.store.acknowledge_control("cancelled")
            raise RunCancelled("run cancelled at a safe checkpoint")

    def _stage_dir(self, stage: str) -> Path:
        return self.artifacts / stage

    def _run_stage(
        self,
        stage: str,
        builder: Callable[[Path], dict[str, Any]],
        *,
        resumable: bool = False,
    ) -> dict[str, Any]:
        final = self._stage_dir(stage)
        self._enforce_control()
        current = self.store.stage_status(stage)
        if current["status"] == "complete" and (
            final.is_dir() or current["detail"].get("pruned") is True
        ):
            return current["detail"]
        building = self.artifacts / f".{stage}.building"
        if building.exists() and not resumable:
            shutil.rmtree(building)
        building.mkdir(parents=True, exist_ok=True)
        _clean_temporary_files(self.store.run_dir)
        _check_budget(self.spec, self.store.run_dir)
        self.store.set_stage(stage, "running", {"building": str(building)})
        self.store.set_meta("run_state", "running")
        try:
            detail = builder(building)
            _check_budget(self.spec, self.store.run_dir)
            if final.exists():
                shutil.rmtree(final)
            building.replace(final)
            detail = {**detail, "artifact_sha256": directory_sha256(final)}
            write_json_atomic(final / "stage-manifest.json", detail)
            self.store.set_stage(stage, "complete", detail)
            self.store.append_event("stage_complete", {"stage": stage, **detail})
            return detail
        except (RunPaused, RunCancelled) as error:
            state = "paused" if isinstance(error, RunPaused) else "cancelled"
            detail = {"message": str(error), "resumable": resumable}
            self.store.set_stage(stage, state, detail)
            self.store.append_event(f"stage_{state}", {"stage": stage, **detail})
            if not resumable:
                shutil.rmtree(building, ignore_errors=True)
            raise
        except Exception as error:
            detail = {"error": f"{type(error).__name__}: {error}", "resumable": resumable}
            self.store.set_stage(stage, "failed", detail)
            self.store.append_event("stage_failed", {"stage": stage, **detail})
            if not resumable:
                shutil.rmtree(building, ignore_errors=True)
            raise
        finally:
            _clean_temporary_files(self.store.run_dir)

    def _acquire_one(
        self, index: int, source: Any, directory: Path, source_log_dir: Path
    ) -> tuple[int, int]:
        """Acquire one source into its per-source log; return (rows, bytes).

        On any failure the partial source log is removed and the exception
        propagates; the caller decides whether to checkpoint or fail the
        stage. Safe to run concurrently for distinct source indexes: each
        source owns its log file, and blob writes are content-addressed
        and atomic.
        """
        source_log = source_log_dir / f"{index:06d}.jsonl"
        source_log.unlink(missing_ok=True)
        adapter = self.adapters.resolve(source)
        rows = 0
        byte_sum = 0
        try:
            for item in adapter.acquire(source, directory):
                _append_jsonl(
                    source_log,
                    {
                        "source_index": index,
                        "source_id": item.source_id,
                        "source_uri": item.source_uri,
                        "blob": item.local_path.relative_to(directory).as_posix(),
                        "raw_sha256": item.raw_sha256,
                        "size_bytes": item.size_bytes,
                        "media_type": item.media_type,
                        "retrieved_at": item.retrieved_at,
                        "group_key": item.group_key,
                        "rights_status": item.rights_status,
                        "license": item.license,
                        "payload_type": source.payload_type,
                        "adapter": adapter.name,
                        "metadata": item.metadata,
                    },
                )
                rows += 1
                byte_sum += item.size_bytes
                _check_budget(self.spec, self.store.run_dir)
                self._enforce_control()
        except Exception:
            source_log.unlink(missing_ok=True)
            raise
        return rows, byte_sum

    def _acquire_http_parallel(
        self,
        pending: list[tuple[int, Any]],
        directory: Path,
        source_log_dir: Path,
        completed: set[int],
        completed_path: Path,
        workers: int,
    ) -> None:
        """Acquire HTTP sources concurrently, checkpointing as they land.

        Shared writes (checkpoint file, stage detail) are serialized under
        one lock; per-source logs and blobs never contend. On pause,
        cancel, or failure, pending work is cancelled and in-flight
        sources drain: successes are checkpointed, failures keep their
        logs deleted, so resume re-acquires exactly the unfinished set.
        """
        lock = threading.Lock()
        totals = {"objects": 0, "bytes": 0}
        for index in sorted(completed):
            for row in _jsonl(source_log_dir / f"{index:06d}.jsonl"):
                totals["objects"] += 1
                totals["bytes"] += int(row["size_bytes"])

        def record(index: int, rows: int, byte_sum: int) -> None:
            with lock:
                if index in completed:
                    return
                completed.add(index)
                totals["objects"] += rows
                totals["bytes"] += byte_sum
                write_json_atomic(completed_path, {"source_indexes": sorted(completed)})
                self.store.set_stage(
                    "acquire",
                    "running",
                    {
                        "completed_sources": len(completed),
                        "total_sources": len(self.spec.sources),
                        "remaining_sources": len(self.spec.sources) - len(completed),
                        "object_count": totals["objects"],
                        "raw_bytes": totals["bytes"],
                    },
                )

        futures: dict[Any, int] = {}
        handled: set[int] = set()

        def collect(future: Any, *, swallow: bool) -> None:
            index = futures[future]
            if index in handled:
                return
            handled.add(index)
            try:
                rows, byte_sum = future.result()
            except Exception:
                if swallow:
                    return
                raise
            record(index, rows, byte_sum)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for index, source in pending:
                futures[pool.submit(self._acquire_one, index, source, directory, source_log_dir)] = index
            try:
                for future in as_completed(futures):
                    collect(future, swallow=False)
            except (RunPaused, RunCancelled):
                for future in futures:
                    future.cancel()
                for future in as_completed(futures):
                    collect(future, swallow=True)
                raise
            except Exception:
                for future in futures:
                    future.cancel()
                for future in as_completed(futures):
                    collect(future, swallow=True)
                _prune_unreferenced_blobs(
                    directory,
                    [source_log_dir / f"{value:06d}.jsonl" for value in sorted(completed)],
                )
                raise

    def acquire(self) -> dict[str, Any]:
        def build(directory: Path) -> dict[str, Any]:
            completed_path = directory / "completed-sources.json"
            source_log_dir = directory / "source-objects"
            source_log_dir.mkdir(exist_ok=True)
            completed = set()
            if completed_path.is_file():
                completed = set(json.loads(completed_path.read_text()).get("source_indexes", []))
            completed_logs = [source_log_dir / f"{index:06d}.jsonl" for index in completed]
            _prune_unreferenced_blobs(directory, completed_logs)
            def record_sequential(index: int) -> None:
                completed.add(index)
                write_json_atomic(completed_path, {"source_indexes": sorted(completed)})
                current_logs = [
                    source_log_dir / f"{value:06d}.jsonl" for value in sorted(completed)
                ]
                current_objects = [row for log in current_logs for row in _jsonl(log)]
                self.store.set_stage(
                    "acquire",
                    "running",
                    {
                        "completed_sources": len(completed),
                        "total_sources": len(self.spec.sources),
                        "remaining_sources": len(self.spec.sources) - len(completed),
                        "object_count": len(current_objects),
                        "raw_bytes": sum(int(row["size_bytes"]) for row in current_objects),
                    },
                )

            def run_sequential(items: list[tuple[int, Any]]) -> None:
                for index, source in items:
                    try:
                        self._acquire_one(index, source, directory, source_log_dir)
                    except Exception:
                        _prune_unreferenced_blobs(
                            directory,
                            [source_log_dir / f"{value:06d}.jsonl" for value in completed],
                        )
                        raise
                    record_sequential(index)
                    self._enforce_control()

            pending = [
                (index, source)
                for index, source in enumerate(self.spec.sources)
                if index not in completed
            ]
            workers = max(1, int(getattr(self.spec.budget, "acquire_workers", 1) or 1))
            if workers <= 1:
                run_sequential(pending)
            else:
                http_pending = [
                    (index, source)
                    for index, source in pending
                    if self.adapters.resolve(source).name == "http"
                ]
                other_pending = [
                    (index, source)
                    for index, source in pending
                    if self.adapters.resolve(source).name != "http"
                ]
                # Git clones and crawls share work directories; keep them
                # sequential. HTTP/API sources parallelize safely.
                run_sequential(other_pending)
                if http_pending:
                    self._acquire_http_parallel(
                        http_pending,
                        directory,
                        source_log_dir,
                        completed,
                        completed_path,
                        workers,
                    )
            logs = [source_log_dir / f"{index:06d}.jsonl" for index in sorted(completed)]
            objects = [row for log in logs for row in _jsonl(log)]
            object_log = directory / "objects.jsonl"
            temporary = directory / ".objects.jsonl.tmp"
            with temporary.open("w", encoding="utf-8") as handle:
                for row in objects:
                    handle.write(canonical_json(row) + "\n")
            temporary.replace(object_log)
            return {
                "source_count": len(completed),
                "object_count": len(objects),
                "raw_bytes": sum(int(row["size_bytes"]) for row in objects),
            }

        return self._run_stage("acquire", build, resumable=True)

    def normalize(self) -> dict[str, Any]:
        source_dir = self._stage_dir("acquire")

        def build(directory: Path) -> dict[str, Any]:
            rows = list(_jsonl(source_dir / "objects.jsonl"))
            workers = max(1, int(getattr(self.spec.budget, "normalize_workers", 1) or 1))
            if workers <= 1:
                records = _extract_rows((str(source_dir), rows))
            else:
                # PDF extraction is pure-Python CPU work; a process pool
                # uses real cores. executor.map preserves input order.
                # Spawn context: pyarrow leaves threads alive after
                # earlier stages, and forking a multi-threaded process
                # deadlocks children on inherited locks.
                chunks = [rows[i : i + 100] for i in range(0, len(rows), 100)]
                with ProcessPoolExecutor(
                    max_workers=workers,
                    mp_context=multiprocessing.get_context("spawn"),
                ) as pool:
                    records = [
                        record
                        for chunk_records in pool.map(
                            _extract_rows, [(str(source_dir), chunk) for chunk in chunks]
                        )
                        for record in chunk_records
                    ]
            reports: dict[str, Any] = {}
            candidates: list[dict[str, Any]] = []
            with tempfile.TemporaryDirectory(prefix="dataset-factory-transform-") as scratch:
                transform_root = Path(scratch)
                for transformer in self.transformers:
                    if not transformer.applies_to(records, self.spec):
                        continue
                    work = transform_root / transformer.name
                    work.mkdir(parents=True, exist_ok=True)
                    result = transformer.transform(records, self.spec, work)
                    records = result.records
                    candidates.extend(result.sft_candidates)
                    reports[transformer.name] = result.report
            if candidates:
                with (directory / "derivative-sft.jsonl").open("w", encoding="utf-8") as handle:
                    for candidate in candidates:
                        handle.write(canonical_json(candidate) + "\n")
            write_json_atomic(directory / "transform-report.json", reports)
            count = _write_records(directory / "records.parquet", records)
            errors = sum(bool(row["extraction_errors"]) for row in records)
            return {
                "record_count": count,
                "extraction_error_count": errors,
                "transformers": sorted(reports),
                "derivative_sft_candidates": len(candidates),
            }

        return self._run_stage("normalize", build)

    def sanitize(self) -> dict[str, Any]:
        input_path = self._stage_dir("normalize") / "records.parquet"

        def build(directory: Path) -> dict[str, Any]:
            records = [classify_record(row, self.spec) for row in _read_records(input_path)]
            finding_counts: Counter[str] = Counter()
            for validator in self.validators:
                applicable = [
                    record
                    for record in records
                    if validator.applies_to(record["payload_type"])
                ]
                batch = getattr(validator, "validate_many", None)
                if callable(batch):
                    by_record = batch(applicable)
                else:
                    by_record = {
                        record["record_id"]: list(validator.validate(record))
                        for record in applicable
                    }
                for record in applicable:
                    for finding in by_record.get(record["record_id"], []):
                        code = f"validator:{validator.name}:{finding.code}"
                        finding_counts[code] += 1
                        if finding.disposition == "annotation":
                            record["exclusion_reasons"] = sorted(
                                set(record["exclusion_reasons"] + [code])
                            )
                        elif finding.disposition == "quarantine":
                            record["status"] = "quarantine"
                            record["split"] = "excluded"
                            record["exclusion_reasons"] = sorted(
                                set(record["exclusion_reasons"] + [code])
                            )
                        else:
                            if record["status"] == "eligible":
                                record["status"] = "excluded"
                                record["split"] = "excluded"
                            record["exclusion_reasons"] = sorted(
                                set(record["exclusion_reasons"] + [code])
                            )
            _write_records(directory / "records.parquet", records)
            statuses = Counter(row["status"] for row in records)
            return {
                "record_count": len(records),
                "status_counts": dict(sorted(statuses.items())),
                "validators": sorted(validator.name for validator in self.validators),
                "validator_findings": dict(sorted(finding_counts.items())),
            }

        return self._run_stage("sanitize", build)

    def index(self) -> dict[str, Any]:
        input_path = self._stage_dir("sanitize") / "records.parquet"

        def build(directory: Path) -> dict[str, Any]:
            records = _read_records(input_path)
            groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for row in records:
                groups[row["content_sha256"]].append(row)
            duplicate_count = 0
            priority = {"eligible": 0, "quarantine": 1, "excluded": 2}
            for duplicates in groups.values():
                duplicates.sort(
                    key=lambda row: (
                        priority.get(row["status"], 9),
                        row["source_uri"],
                        row["path"],
                        row["record_id"],
                    )
                )
                winner = duplicates[0]
                for row in duplicates[1:]:
                    row["duplicate_of"] = winner["record_id"]
                    row["status"] = "excluded"
                    row["split"] = "excluded"
                    row["exclusion_reasons"] = sorted(
                        set(row["exclusion_reasons"] + ["exact-duplicate"])
                    )
                    duplicate_count += 1
            near_duplicate_count = 0
            near_cluster_count = 0
            by_id = {row["record_id"]: row for row in records}
            for clusterer in self.duplicate_clusterers:
                candidates = [row for row in records if row["status"] == "eligible"]
                for cluster in clusterer.clusters(candidates):
                    members = [by_id[record_id] for record_id in cluster if record_id in by_id]
                    members = [row for row in members if row["status"] == "eligible"]
                    if len(members) < 2:
                        continue
                    near_cluster_count += 1
                    members.sort(
                        key=lambda row: (
                            {"train": 0, "validation": 1, "test": 2}.get(row["split"], 9),
                            -int(row.get("size_bytes") or 0),
                            row["source_uri"],
                            row["path"],
                            row["record_id"],
                        )
                    )
                    winner = members[0]
                    for row in members[1:]:
                        row["duplicate_of"] = winner["record_id"]
                        row["status"] = "excluded"
                        row["split"] = "excluded"
                        row["exclusion_reasons"] = sorted(
                            set(row["exclusion_reasons"] + [f"near-duplicate:{clusterer.name}"])
                        )
                        near_duplicate_count += 1
            records.sort(key=lambda row: row["record_id"])
            _write_records(directory / "records.parquet", records)
            return {
                "record_count": len(records),
                "exact_duplicate_count": duplicate_count,
                "near_duplicate_count": near_duplicate_count,
                "near_duplicate_cluster_count": near_cluster_count,
                "duplicate_clusterers": sorted(item.name for item in self.duplicate_clusterers),
                "unique_content_count": len(groups),
            }

        return self._run_stage("index", build)

    def audit(self) -> dict[str, Any]:
        input_path = self._stage_dir("index") / "records.parquet"

        def build(directory: Path) -> dict[str, Any]:
            records = _read_records(input_path)
            failures: list[str] = []
            ids = {row["record_id"] for row in records}
            groups: dict[str, set[str]] = defaultdict(set)
            for row in records:
                expected = sha256_text(
                    row["content"] if row["payload_type"] != "table" else row["payload_json"]
                )
                if row["content_sha256"] != expected:
                    failures.append(f"content hash mismatch: {row['record_id']}")
                if row["status"] == "eligible":
                    if row["rights_status"] != "verified":
                        failures.append(f"eligible record lacks verified rights: {row['record_id']}")
                    if row["sensitive_flags"]:
                        failures.append(f"eligible record has sensitive flags: {row['record_id']}")
                    groups[row["group_key"] or row["record_id"]].add(row["split"])
                if row["duplicate_of"] and row["duplicate_of"] not in ids:
                    failures.append(f"missing duplicate target: {row['record_id']}")
            for group, splits in groups.items():
                if len(splits) > 1:
                    failures.append(f"group split leakage: {group}: {sorted(splits)}")
            status_counts = Counter(row["status"] for row in records)
            split_counts = Counter(row["split"] for row in records if row["status"] == "eligible")
            report = {
                "passed": not failures,
                "record_count": len(records),
                "status_counts": dict(sorted(status_counts.items())),
                "eligible_split_counts": dict(sorted(split_counts.items())),
                "failure_count": len(failures),
                "failures": failures[:1000],
                "transformers": json.loads(
                    (self._stage_dir("normalize") / "transform-report.json").read_text()
                ),
            }
            _write_records(directory / "records.parquet", records)
            derivative = self._stage_dir("normalize") / "derivative-sft.jsonl"
            if derivative.is_file():
                shutil.copyfile(derivative, directory / "derivative-sft.jsonl")
            write_json_atomic(directory / "audit-report.json", report)
            return report

        result = self._run_stage("audit", build)
        if not result["passed"]:
            self.store.set_stage("audit", "failed", result)
            raise RuntimeError(
                f"audit failed with {result['failure_count']} invariant violation(s); report preserved"
            )
        for stage in ("normalize", "sanitize", "index"):
            path = self._stage_dir(stage)
            if path.is_dir():
                detail = self.store.stage_status(stage)["detail"]
                shutil.rmtree(path)
                self.store.set_stage(
                    stage,
                    "complete",
                    {
                        **detail,
                        "pruned": True,
                        "artifact_retained": False,
                        "pruned_after": "audit",
                    },
                )
        return result

    def corpus(self) -> dict[str, Any]:
        input_path = self._stage_dir("audit") / "records.parquet"

        def build(directory: Path) -> dict[str, Any]:
            audit = json.loads((self._stage_dir("audit") / "audit-report.json").read_text())
            if not audit["passed"]:
                raise RuntimeError("cannot package a corpus from a failed audit")
            eligible = [row for row in _read_records(input_path) if row["status"] == "eligible"]
            split_counts: dict[str, int] = {}
            for split in ("train", "validation", "test"):
                rows = [row for row in eligible if row["split"] == split]
                if rows:
                    _write_partitioned_records(
                        directory / "data" / f"split={split}" / "part-00000.parquet",
                        rows,
                        partition_field="split",
                    )
                split_counts[split] = len(rows)
            manifest = {
                "name": self.spec.name,
                "spec_sha256": self.spec.sha256,
                "created_at": utc_now(),
                "record_count": len(eligible),
                "split_counts": split_counts,
                "dataset_design": self.spec.metadata.get("dataset_design"),
                "schema": "dataset_factory.record.v1",
            }
            write_json_atomic(directory / "manifest.json", manifest)
            licenses = sorted({row["license"] for row in eligible if row.get("license")})
            (directory / "README.md").write_text(
                f"# {self.spec.name}\n\n"
                f"Immutable corpus snapshot for: {self.spec.question}\n\n"
                f"- As of: `{self.spec.as_of}`\n"
                f"- Records: `{len(eligible)}`\n"
                f"- Splits: `{json.dumps(split_counts, sort_keys=True)}`\n"
                f"- Source licenses represented: `{', '.join(licenses) or 'none'}`\n"
                f"- Specification SHA-256: `{self.spec.sha256}`\n\n"
                "See the sibling audit and rights artifacts before use. Prompt-injection annotations are data, not instructions.\n",
                encoding="utf-8",
            )
            _write_checksums(directory)
            return manifest

        return self._run_stage("corpus", build)

    def _deterministic_sft(self, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        recipes = set(self.spec.sft.recipes)
        examples: list[dict[str, Any]] = []
        for row in records:
            if row["status"] != "eligible":
                continue
            payload = json.loads(row["payload_json"] or "{}")
            fields = payload.get("fields") if isinstance(payload, dict) else None
            if not isinstance(fields, dict):
                continue
            instruction = output = input_text = ""
            recipe = ""
            if "existing_labels" in recipes:
                if fields.get("instruction") and fields.get("output"):
                    instruction, output = str(fields["instruction"]), str(fields["output"])
                    input_text = str(fields.get("input") or "")
                    recipe = "existing-labels"
                elif fields.get("question") and fields.get("answer"):
                    instruction, output = str(fields["question"]), str(fields["answer"])
                    recipe = "question-answer"
            if not recipe and "deterministic_pair" in recipes and fields.get("before") and fields.get("after"):
                instruction = str(fields.get("instruction") or "Transform the input into the corrected output.")
                input_text, output = str(fields["before"]), str(fields["after"])
                recipe = "before-after"
            if not recipe:
                continue
            examples.append(
                {
                    "example_id": f"sft-{sha256_text(row['record_id'] + ':' + recipe)[:24]}",
                    "split": row["split"],
                    "system_prompt": "",
                    "instruction": instruction,
                    "input": input_text,
                    "output": output,
                    "synthetic": False,
                    "recipe": recipe,
                    "evidence_record_ids": [row["record_id"]],
                    "generator_metadata_json": "{}",
                }
            )
        return examples

    def _verify_candidate_oracle(
        self,
        value: dict[str, Any],
        evidence: list[dict[str, Any]],
    ) -> tuple[dict[str, Any] | None, str | None]:
        request = value.get("oracle")
        if request is None:
            return None, None
        if not isinstance(request, dict):
            return None, "invalid-oracle-request"
        name = str(request.get("name") or "")
        payload = request.get("request")
        if not name or not isinstance(payload, dict):
            return None, "invalid-oracle-request"
        matches = [oracle for oracle in self.candidate_oracles if oracle.name == name]
        if len(matches) != 1:
            return None, "unknown-or-ambiguous-oracle"
        try:
            result = matches[0].verify(payload, value, evidence)
        except Exception as error:
            return None, f"oracle-error:{type(error).__name__}"
        detail = {
            "name": name,
            "passed": result.passed,
            "code": result.code,
            "metadata": result.metadata,
        }
        return detail, None if result.passed else f"oracle-failed:{result.code}"

    def _synthetic_sft(
        self, records: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
        record_by_id = {row["record_id"]: row for row in records if row["status"] == "eligible"}
        accepted: list[dict[str, Any]] = []
        rejected: list[str] = []
        evaluations: dict[str, dict[str, Any]] = {}
        for index, value in enumerate(_jsonl(self.store.run_dir / "sft-candidates.jsonl")):
            evidence = [str(item) for item in value.get("evidence_record_ids") or []]
            missing = [item for item in evidence if item not in record_by_id]
            splits = {record_by_id[item]["split"] for item in evidence if item in record_by_id}
            combined = "".join(str(value.get(key) or "") for key in ("system_prompt", "instruction", "input", "output"))
            reasons = []
            if not self.spec.sft.allow_synthetic or "grounded_synthesis" not in self.spec.sft.recipes:
                reasons.append("synthetic-disabled")
            if not evidence or missing:
                reasons.append("missing-eligible-evidence")
            if len(splits) != 1:
                reasons.append("cross-split-evidence")
            if not value.get("grounded") or not value.get("verifier_passed"):
                reasons.append("grounding-verification-failed")
            if not str(value.get("instruction") or "").strip() or not str(value.get("output") or "").strip():
                reasons.append("empty-instruction-or-output")
            if len(combined.encode("utf-8")) > self.spec.sft.max_combined_bytes:
                reasons.append("example-too-large")
            oracle_result, oracle_error = self._verify_candidate_oracle(
                value,
                [record_by_id[item] for item in evidence if item in record_by_id],
            )
            if value.get("oracle") is not None and len(
                canonical_json(value["oracle"]).encode("utf-8")
            ) > self.spec.sft.max_combined_bytes:
                reasons.append("oracle-request-too-large")
            if oracle_error:
                reasons.append(oracle_error)
            evaluation = value.get("evaluation")
            if evaluation is not None:
                if not isinstance(evaluation, dict) or not all(
                    str(evaluation.get(key) or "").strip()
                    for key in ("evaluation_id", "prompt", "expected")
                ):
                    reasons.append("invalid-evaluation")
                elif not isinstance(evaluation.get("required_facts", []), list) or not all(
                    isinstance(item, str) and item.strip()
                    for item in evaluation.get("required_facts", [])
                ):
                    reasons.append("invalid-evaluation-facts")
                elif len(canonical_json(evaluation).encode("utf-8")) > self.spec.sft.max_combined_bytes:
                    reasons.append("evaluation-too-large")
                elif str(evaluation["prompt"]).strip() == str(value.get("instruction") or "").strip():
                    reasons.append("evaluation-training-prompt-collision")
            if reasons:
                rejected.append(f"candidate {index}: {','.join(reasons)}")
                continue
            identifier = object_sha256({"candidate": value, "index": index})[:24]
            generator_metadata = dict(value.get("generator_metadata") or {})
            generator_metadata.pop("oracle_result", None)
            if oracle_result:
                generator_metadata["oracle_result"] = oracle_result
            accepted.append(
                {
                    "example_id": f"sft-{identifier}",
                    "split": next(iter(splits)),
                    "system_prompt": str(value.get("system_prompt") or ""),
                    "instruction": str(value["instruction"]),
                    "input": str(value.get("input") or ""),
                    "output": str(value["output"]),
                    "synthetic": True,
                    "recipe": "grounded-synthesis",
                    "evidence_record_ids": evidence,
                    "generator_metadata_json": canonical_json(generator_metadata),
                }
            )
            if isinstance(evaluation, dict):
                evaluation_id = str(evaluation["evaluation_id"])
                evaluations.setdefault(
                    evaluation_id,
                    {
                        **evaluation,
                        "evidence_record_ids": evidence,
                        "oracle_result": oracle_result,
                    },
                )
        return accepted, rejected, [evaluations[key] for key in sorted(evaluations)]

    def _transformed_sft(
        self, records: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[str], list[dict[str, Any]]]:
        if "deterministic_transform" not in self.spec.sft.recipes:
            return [], [], []
        eligible = {
            row["record_id"]: row for row in records if row["status"] == "eligible"
        }
        accepted: list[dict[str, Any]] = []
        rejected: list[str] = []
        evaluations: dict[str, dict[str, Any]] = {}
        path = self._stage_dir("audit") / "derivative-sft.jsonl"
        for index, value in enumerate(_jsonl(path)):
            evidence_id = str(value.get("evidence_record_id") or "")
            evidence = eligible.get(evidence_id)
            kind = str(value.get("kind") or "transform")
            view = str(value.get("view") or "full")
            metadata = dict(value.get("metadata") or {})
            if kind == "capability":
                instruction = str(value.get("instruction") or "")
                input_text = str(value.get("input") or "")
                output = str(value.get("output") or "")
            else:
                instruction = str(
                    value.get("instruction")
                    or "Apply the validated deterministic transformation."
                )
                input_text = str(value.get("before") or "")
                output = str(value.get("after") or "")
            reasons = []
            if evidence is None:
                reasons.append("missing-eligible-evidence")
            elif value.get("fixed_content_sha256") != evidence["content_sha256"]:
                reasons.append("fixed-content-hash-mismatch")
            if not instruction.strip() or not output.strip():
                reasons.append("empty-instruction-or-output")
            if kind == "transform":
                if not input_text or input_text == output:
                    reasons.append("invalid-before-after")
                expected_before = value.get("before_sha256") or (
                    value.get("original_content_sha256") if view == "full" else None
                )
                expected_after = value.get("after_sha256") or (
                    value.get("fixed_content_sha256") if view == "full" else None
                )
                if sha256_text(input_text) != expected_before:
                    reasons.append("before-hash-mismatch")
                if sha256_text(output) != expected_after:
                    reasons.append("after-hash-mismatch")
                if view == "full" and sha256_text(input_text) != value.get(
                    "original_content_sha256"
                ):
                    reasons.append("original-content-hash-mismatch")
            elif kind == "capability":
                pass
            else:
                reasons.append("unsupported-derivative-kind")
            if len((instruction + input_text + output).encode("utf-8")) > self.spec.sft.max_combined_bytes:
                reasons.append("example-too-large")
            if not value.get("validated"):
                reasons.append("transform-not-validated")
            if reasons:
                rejected.append(f"derivative {index}: {','.join(reasons)}")
                continue
            example = {
                "example_id": f"sft-{object_sha256(value)[:24]}",
                "split": evidence["split"],
                "system_prompt": "",
                "instruction": instruction,
                "input": input_text,
                "output": output,
                "synthetic": False,
                "recipe": str(value.get("recipe") or "deterministic-transform"),
                "evidence_record_ids": [evidence_id],
                "generator_metadata_json": canonical_json(metadata),
            }
            if kind == "capability":
                evaluation = value.get("evaluation")
                if isinstance(evaluation, dict) and evaluation.get("evaluation_id"):
                    evaluations.setdefault(str(evaluation["evaluation_id"]), evaluation)
            accepted.append(example)

        transforms: list[dict[str, Any]] = []
        capabilities: dict[str, list[dict[str, Any]]] = defaultdict(list)
        seen_capabilities: set[tuple[str, str, str]] = set()
        for example in sorted(accepted, key=lambda row: row["example_id"]):
            metadata = json.loads(example["generator_metadata_json"] or "{}")
            if metadata.get("view") != "capability":
                transforms.append(example)
                continue
            group = str(
                metadata.get("capability_group")
                or metadata.get("capability_id")
                or "ungrouped"
            )
            key = (group, example["instruction"], example["output"])
            if key in seen_capabilities:
                continue
            seen_capabilities.add(key)
            capabilities[group].append(example)
        limit = self.spec.sft.max_capability_examples_per_group
        balanced = transforms[:]
        for group in sorted(capabilities):
            balanced.extend(capabilities[group][:limit])
        return balanced, rejected, [evaluations[key] for key in sorted(evaluations)]

    def sft(self) -> dict[str, Any]:
        input_path = self._stage_dir("audit") / "records.parquet"

        def build(directory: Path) -> dict[str, Any]:
            records = _read_records(input_path)
            examples = self._deterministic_sft(records)
            derivative, derivative_rejected, derivative_evaluations = self._transformed_sft(records)
            examples.extend(derivative)
            synthetic, rejected, synthetic_evaluations = self._synthetic_sft(records)
            examples.extend(synthetic)
            rejected.extend(derivative_rejected)
            examples = _balance_capability_examples(
                examples, self.spec.sft.max_capability_examples_per_group
            )
            capability_evaluations = sorted(
                [*derivative_evaluations, *synthetic_evaluations],
                key=lambda value: str(value.get("evaluation_id") or ""),
            )
            examples.sort(key=lambda row: row["example_id"])
            if examples:
                for split in ("train", "validation", "test"):
                    split_examples = [row for row in examples if row["split"] == split]
                    if not split_examples:
                        continue
                    table = pa.Table.from_pylist(split_examples, schema=SFT_SCHEMA)
                    pq.write_table(table, directory / f"{split}.parquet", compression="zstd")
                    if self.spec.sft.write_chatml:
                        chatml_dir = directory / "chatml"
                        chatml_dir.mkdir(exist_ok=True)
                        chatml = pa.Table.from_pylist(
                            [_chatml_example(row) for row in split_examples],
                            schema=CHATML_SCHEMA,
                        )
                        pq.write_table(
                            chatml,
                            chatml_dir / f"{split}.parquet",
                            compression="zstd",
                        )
            else:
                write_json_atomic(directory / "not-applicable.json", {"reason": "no valid SFT examples"})
            if capability_evaluations:
                with (directory / "capability-eval.jsonl").open("w", encoding="utf-8") as handle:
                    for evaluation in capability_evaluations:
                        handle.write(canonical_json(evaluation) + "\n")

            derivative_metadata = [
                json.loads(row["generator_metadata_json"] or "{}") for row in derivative
            ]
            all_metadata = [
                json.loads(row["generator_metadata_json"] or "{}") for row in examples
            ]
            views = Counter(str(value.get("view") or "unspecified") for value in all_metadata)
            derivative_views = Counter(
                str(value.get("view") or "full") for value in derivative_metadata
            )
            capability_groups = Counter(
                str(
                    value.get("capability_group")
                    or value.get("capability_id")
                    or "ungrouped"
                )
                for value in all_metadata
                if value.get("view") == "capability"
            )
            oracle_counts = Counter(
                str(dict(value.get("oracle_result") or {}).get("name") or "unknown")
                for value in all_metadata
                if value.get("oracle_result")
            )
            changed_fractions = [
                float(value["changed_line_fraction"])
                for value in derivative_metadata
                if value.get("changed_line_fraction") is not None
            ]
            full_metadata = [value for value in derivative_metadata if value.get("view") == "full"]
            copy_heavy_count = sum(
                float(value.get("changed_line_fraction") or 0) < self.spec.sft.copy_heavy_threshold
                for value in full_metadata
            )
            combined_bytes = [
                float(
                    len(
                        (row["system_prompt"] + row["instruction"] + row["input"] + row["output"]).encode(
                            "utf-8"
                        )
                    )
                )
                for row in examples
            ]
            report = {
                "passed": not rejected,
                "dataset_design": self.spec.metadata.get("dataset_design"),
                "example_count": len(examples),
                "synthetic_count": len(synthetic),
                "deterministic_transform_count": len(derivative),
                "view_counts": dict(sorted(views.items())),
                "derivative_view_counts": dict(sorted(derivative_views.items())),
                "capability_group_counts": dict(sorted(capability_groups.items())),
                "oracle_counts": dict(sorted(oracle_counts.items())),
                "capability_evaluation_count": len(capability_evaluations),
                "rejected_candidate_count": len(rejected),
                "rejections": rejected[:1000],
                "split_counts": dict(sorted(Counter(row["split"] for row in examples).items())),
                "copy_audit": {
                    "threshold": self.spec.sft.copy_heavy_threshold,
                    "full_file_count": len(full_metadata),
                    "copy_heavy_full_file_count": copy_heavy_count,
                    "changed_line_fraction_p50": _percentile(changed_fractions, 0.50),
                    "changed_line_fraction_p95": _percentile(changed_fractions, 0.95),
                },
                "combined_bytes": {
                    "p50": int(_percentile(combined_bytes, 0.50)),
                    "p95": int(_percentile(combined_bytes, 0.95)),
                    "max": int(max(combined_bytes, default=0)),
                    "note": "Byte lengths are tokenizer-independent; compute model-token lengths before training.",
                },
                "chatml_written": bool(examples and self.spec.sft.write_chatml),
            }
            write_json_atomic(directory / "sft-audit.json", report)
            (directory / "README.md").write_text(
                f"# {self.spec.name} SFT\n\n"
                f"Evidence-grounded supervised examples derived from corpus `{self.spec.sha256}`.\n\n"
                f"- Examples: `{len(examples)}`\n"
                f"- Synthetic: `{len(synthetic)}`\n"
                f"- Splits: `{json.dumps(report['split_counts'], sort_keys=True)}`\n\n"
                "Native ChatML files are under `chatml/`, partitioned by split. Capability checks are "
                "held out in `capability-eval.jsonl`. Synthetic examples require eligible evidence records "
                "and deterministic verifier acceptance.\n",
                encoding="utf-8",
            )
            _write_checksums(directory)
            return report

        result = self._run_stage("sft", build)
        if not result["passed"]:
            self.store.set_stage("sft", "failed", result)
            raise RuntimeError(
                f"SFT audit rejected {result['rejected_candidate_count']} candidate(s); report preserved"
            )
        if (
            "grounded_synthesis" in self.spec.sft.recipes
            and self.spec.sft.allow_synthetic
            and not (self.store.run_dir / "sft-candidates.jsonl").exists()
        ):
            request_id = self.store.request_agent(
                "grounded_sft",
                {
                    "spec_sha256": self.spec.sha256,
                    "approved_specification": self.spec.to_dict(),
                    "audit_records": str(self._stage_dir("audit") / "records.parquet"),
                    "submission_path": str(self.store.run_dir / "sft-candidates.jsonl"),
                },
            )
            self.store.set_stage("sft", "awaiting_agent", {**result, "request_id": request_id})
            return {**result, "request_id": request_id, "status": "awaiting_agent"}
        return result

    def rights(self) -> dict[str, Any]:
        def build(directory: Path) -> dict[str, Any]:
            audited = _read_records(self._stage_dir("audit") / "records.parquet")
            released = [row for row in audited if row["status"] == "eligible"]
            sources = []
            for index, source in enumerate(self.spec.sources):
                sources.append(
                    {
                        "source_index": index,
                        "uri": source.uri,
                        "status": source.rights.status,
                        "license": source.rights.license,
                        "evidence_uri": source.rights.evidence_uri,
                        "notes": source.rights.notes,
                    }
                )
            verified = sum(row["status"] == "verified" for row in sources)
            unverified_release_records = sum(
                row["rights_status"] != "verified" for row in released
            )
            notice_names = re.compile(
                r"^(?:license|licence|notice|copying|copyright)(?:\.[a-z0-9_-]+)?$",
                re.IGNORECASE,
            )
            notice_rows = [
                row
                for row in audited
                if notice_names.fullmatch(Path(str(row.get("path") or "")).name)
                and str(row.get("content") or "").strip()
            ]
            notice_rows.sort(
                key=lambda row: (row["source_uri"], row["path"], row["content_sha256"])
            )
            total_notice_bytes = sum(len(row["content"].encode("utf-8")) for row in notice_rows)
            notices_truncated = total_notice_bytes > 64 * 1024 * 1024
            remaining = 64 * 1024 * 1024
            with (directory / "THIRD_PARTY_NOTICES.md").open("w", encoding="utf-8") as handle:
                handle.write("# Third-party license and notice files\n\n")
                handle.write(
                    "Verbatim license/notice records retained from the immutable source snapshot. "
                    "The rights report remains authoritative for source-level release eligibility.\n\n"
                )
                for row in notice_rows:
                    content = row["content"].encode("utf-8")
                    if remaining <= 0:
                        break
                    emitted = content[:remaining].decode("utf-8", errors="replace")
                    handle.write(
                        f"## {row['source_uri']} — {row['path']}\n\n"
                        f"Declared license: `{row.get('license') or 'unknown'}`\n\n"
                        "```text\n"
                    )
                    handle.write(emitted)
                    handle.write("\n```\n\n")
                    remaining -= len(content[:remaining])
            report = {
                "passed": unverified_release_records == 0,
                "source_count": len(sources),
                "verified_source_count": verified,
                "unverified_source_count": len(sources) - verified,
                "released_record_count": len(released),
                "unverified_release_record_count": unverified_release_records,
                "notice_file_count": len(notice_rows),
                "notice_bytes": total_notice_bytes,
                "notices_truncated": notices_truncated,
                "release_policy": "Only records from verified sources are eligible for release.",
                "sources": sources,
            }
            write_json_atomic(directory / "rights-report.json", report)
            _write_checksums(directory)
            return report

        return self._run_stage("rights", build)

    def publish(self) -> dict[str, Any]:
        def build(directory: Path) -> dict[str, Any]:
            audit = json.loads((self._stage_dir("audit") / "audit-report.json").read_text())
            rights = json.loads((self._stage_dir("rights") / "rights-report.json").read_text())
            corpus = json.loads((self._stage_dir("corpus") / "manifest.json").read_text())
            sft_status = self.store.stage_status("sft")
            ready = bool(audit["passed"] and rights["passed"] and corpus["record_count"] > 0)
            report = {
                "ready": ready,
                "publication_target": self.spec.publication_target,
                "corpus_record_count": corpus["record_count"],
                "sft_status": sft_status["status"],
                "sft_optional": True,
                "remote_publish_performed": False,
                "note": "Remote publication is intentionally a separate, explicit action.",
            }
            write_json_atomic(directory / "publish-readiness.json", report)
            return report

        result = self._run_stage("publish", build)
        if not result["ready"]:
            self.store.set_stage("publish", "failed", result)
            raise RuntimeError("release is not publication-ready; report preserved")
        return result

    def run(self) -> dict[str, Any]:
        try:
            self.acquire()
            self.normalize()
            self.sanitize()
            self.index()
            self.audit()
            self.corpus()
            self.sft()
            self.rights()
            self.publish()
            _clean_temporary_files(self.store.run_dir)
            if self.store.agent_requests(status="pending") or self.store.agent_requests(
                status="claimed"
            ):
                self.store.set_meta("run_state", "awaiting_agent")
            else:
                self.store.set_meta("run_state", "complete")
            return self.store.status()
        except (RunPaused, RunCancelled):
            raise
        except Exception:
            self.store.set_meta("run_state", "failed")
            raise


def submit_sft_candidates(
    store: RunStore,
    values: list[dict[str, Any]],
    request_id: str | None = None,
    *,
    replace: bool = False,
) -> int:
    path = store.run_dir / "sft-candidates.jsonl"
    if replace:
        temporary = store.run_dir / ".sft-candidates.jsonl.tmp"
        with temporary.open("w", encoding="utf-8") as handle:
            for value in values:
                handle.write(canonical_json(value) + "\n")
        temporary.replace(path)
    else:
        for value in values:
            _append_jsonl(path, value)
    if request_id:
        store.complete_agent_request(request_id, {"candidate_count": len(values), "path": str(path)})
    store.set_stage(
        "sft",
        "pending",
        {"submitted_candidate_count": len(values), "replaced_candidates": replace},
    )
    store.set_stage("publish", "pending", {"reason": "SFT candidates changed"})
    if store.get_meta("approved_spec_sha256"):
        store.set_meta("run_state", "queued")
    return len(values)
