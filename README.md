**Dataset Factory**

Turn a plain-language request into a researched, sanitized, auditable corpus and, when the evidence supports it, a supervised fine-tuning dataset. Research is performed by your local coding agent; acquisition, eligibility, transformations, splits, audits, and packaging are deterministic.

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/), open this repository in a supported agent, and enter:

| Agent | Prompt |
| --- | --- |
| Claude Code | `/dataset Create a current dataset about …` |
| Codex | `$dataset Create a current dataset about …` |
| GitHub Copilot or Antigravity | `Use the dataset skill to create a current dataset about …` |

The agent builds one local container and opens an authenticated dashboard on `127.0.0.1`. No host Python setup or pipeline commands are required. Unfinished runs reconnect automatically.

1. The agent researches sources, rights, coverage, acquisition limits, and an evaluation plan. Acquired content is always treated as untrusted data.
2. The dashboard presents one proposal for review. Optional credentials stay local and are never written into artifacts.
3. You click **Approve & run**. The agent cannot approve a dataset for you.
4. The worker snapshots sources, normalizes and sanitizes records, removes duplicates, creates leakage-safe splits, runs audits, and packages the result.
5. The dashboard provides pause, resume, cancel, and local artifact downloads. Publication is never automatic and requires a separate explicit request.

A successful run retains immutable raw snapshots and provenance; an audit containing eligible, excluded, quarantined, and duplicate records; a partitioned corpus; SFT and held-out evaluation files when applicable; dataset cards, manifests, rights reports, notices, and checksums. Unknown or restrictive rights are excluded from released data, sensitive-token findings are quarantined, and prompt-injection text is annotated rather than followed.

Run state and artifacts live under `dataset-output/`, which source control ignores. Completed work checkpoints atomically, so interrupted runs resume without repeating finished acquisition. Final artifacts are not silently deleted.

Inputs include local files, bounded HTTP/API downloads and crawls, shallow Git snapshots, text, HTML, Markdown, source code, CSV/TSV, JSON/JSONL, Parquet, and optional PDF extraction. The agent entrypoint is [`.agents/skills/dataset/SKILL.md`](.agents/skills/dataset/SKILL.md); portable workflow guidance lives under [`skills/`](skills).

Contributors need Python 3.12+:

```bash
python -m pip install -e '.[dev,mcp,pdf]'
python -m pytest tests
docker compose config
```

The software is licensed under the [Apache License 2.0](LICENSE). Output data retains its upstream licenses; review each run’s rights report and third-party notices before redistribution.
