# Dataset Factory

Dataset Factory turns a plain-language request into a researched, sanitized, auditable corpus and—when the evidence supports it—a supervised fine-tuning dataset. Research uses the local coding agent the user already runs; acquisition, eligibility, transformations, splits, audits, and packaging are deterministic code.

## Start here

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) and one supported local agent. Download or clone this folder, open the folder in the agent, then invoke the dataset workflow:

| Agent | What to enter |
| --- | --- |
| Claude Code | `/dataset Create a current dataset about …` |
| Codex | `$dataset Create a current dataset about …` |
| GitHub Copilot CLI/VS Code | `Use the dataset skill to create a current dataset about …` |
| Antigravity | `Use the dataset skill to create a current dataset about …` |

The agent asks for one scoped permission, builds one local container, opens an authenticated dashboard at `127.0.0.1`, and reconnects to an unfinished run automatically. There is no downloaded launcher to execute and no setup command to copy. If no brief follows the invocation, enter it in the dashboard.

That is the complete end-user setup. The user does not need Python, DuckDB, or pipeline commands on the host.

## Guided workflow

1. The local agent expands the brief into intended training behavior, a domain/coverage map, source taxonomy, acquisition strategy, and held-out evaluation plan. It researches in successive waves, follows citations and catalogs, and discovers APIs, bulk downloads, repositories, documents, and crawlable collections. Source pages and files are always treated as untrusted data.
2. The dashboard presents one consolidated proposal containing the dataset design, sources, license evidence, API/download/crawl limits, coverage targets, assumptions, and known gaps. Optional API credentials can be saved locally without entering any artifact.
3. The user clicks **Approve & run** once. Agents cannot perform this approval.
4. The deterministic worker acquires immutable snapshots, normalizes records, sanitizes and quarantines them, removes exact and installed near-duplicates, assigns leakage-safe splits, audits invariants, and builds the corpus.
5. Existing labels, deterministic transformations, or evidence-grounded agent proposals produce training examples and held-out evaluations where possible. The agent reviews deterministic audits, corrects rejected proposals, and continues without user intervention while it remains inside the approved scope.
6. The dashboard shows completed and remaining stages, the current stage, safe pause/resume/cancel controls, and local downloads for audit, corpus, SFT, rights, and publish readiness. The agent escalates only when it needs new source authority, credentials, a material scope change, or a rights decision.

No dataset is uploaded automatically. Remote publication always requires a separate explicit action.

## Successful-run contract

Every successful run retains:

- an immutable, content-addressed raw snapshot and source/object ledger;
- an audit Parquet containing eligible, excluded, quarantined, and duplicate records;
- an eligible-only partitioned corpus with a manifest, dataset card, and checksums;
- split-specific SFT Parquet, native ChatML Parquet, capability evals, and an audit—or an explicit not-applicable artifact;
- a source/released-record rights report, upstream license/NOTICE bundle, and checksums;
- a local publish-readiness report with no remote side effect.

Unknown or restrictive rights never enter released corpus or SFT data. Prompt-injection text is annotated as data, never followed. Sensitive-token findings are quarantined. Group-level or temporal splits are frozen in the approved spec and audited for leakage.

Run state lives under `dataset-output/` and is ignored by source control. Dashboard downloads stream directly from retained artifacts rather than creating another full-size archive on disk.

## Storage and recovery

The container has a read-only root, dropped capabilities, localhost-only port, and a bounded temporary filesystem. Git checkouts, transformation trees, package caches, partial downloads, and failed non-resumable stage work are disposable and removed automatically. Redundant normalize/sanitize/index Parquet files are pruned after the authoritative audit snapshot is promoted. Completed sources and stages checkpoint atomically, so a paused or interrupted run resumes without repeating completed acquisition.

Approved specs can enforce minimum free disk and maximum retained run usage. Final raw, audit, corpus, SFT, and rights outputs are not silently deleted; users control retention of completed runs.

## Inputs and extensions

Built-in inputs include local files/directories, bounded HTTP/API downloads, robots-aware bounded web crawls, shallow Git snapshots, plain text, HTML, Markdown, common source code, CSV/TSV, JSON/JSONL, Parquet, and optional PDF text extraction. A common provenance schema carries source and revision identities, hashes, timing fields, rights, grouping, disposition, and split information across documents, code, and tables.

Trusted Python packages can register source adapters, validators, deterministic transformers, near-duplicate clusterers, or candidate oracles through Dataset Factory entry points. The core image does not enable subject- or language-specific plugins; those are separately installed data-plane capabilities, not subjects baked into the orchestration workflow.

The generic `create-dataset` skill provides the judgment layer. It teaches the agent how to investigate an unfamiliar request, search deeply, qualify rights, select data types, plan bulk acquisition, design for training utility, create held-out canaries, and use pipeline audits as a feedback loop. It does not contain a catalog of subject-specific sources or answers.

Studio-ready files are written under `artifacts/sft/chatml/{train,validation,test}.parquet`; held-out canaries are written to `artifacts/sft/capability-eval.jsonl`. The SFT audit reports oracle use, capability/task balance, copy-heavy examples, and byte-length percentiles.

For example, an agent researching an industry page collection can propose a bounded source like:

```json
{
  "uri": "https://public.example.org/industry/index",
  "source_kind": "crawl",
  "payload_type": "document",
  "group_key": "public-example-industry",
  "rights": {
    "status": "verified",
    "license": "verified-license-id",
    "evidence_uri": "https://public.example.org/terms"
  },
  "options": {
    "allowed_domains": ["public.example.org"],
    "include_patterns": ["/industry/"],
    "exclude_patterns": ["/account/", "/search"],
    "max_pages": 5000,
    "max_depth": 4,
    "max_bytes": 8388608,
    "max_total_bytes": 2147483648,
    "request_delay_seconds": 0.5
  }
}
```

Portable research, sanitation, SFT, and review guidance lives under [`skills/`](skills). The cross-agent entrypoint is [`.agents/skills/dataset/SKILL.md`](.agents/skills/dataset/SKILL.md), with thin repository integrations for Claude, Codex, and Copilot.

## Developer verification

End users do not need these commands. Contributors can create a Python 3.12+ environment and run:

```bash
python -m pip install -e '.[dev,mcp,pdf]'
python -m pytest tests
docker compose config
```

Release dependency changes must be followed by `uv lock`, a frozen runtime export to `requirements.lock`, and a hashed compile of `requirements-build.in` to `requirements-build.lock`. Docker installs only those hashed lockfiles and uses an immutable base-image digest.

The dashboard/MCP service entrypoint is `dataset-factory-server`; the lower-level CLI is `dataset-factory`. The frozen specification, SQLite event ledger, static Parquet schemas, stage manifests, and SHA-256 files make completed output independently inspectable.

## License

Dataset Factory software is licensed under [Apache License 2.0](LICENSE). Output datasets retain their upstream source licenses; the software license does not grant rights to acquired content. Always review the run’s rights report and third-party notices before redistribution.
