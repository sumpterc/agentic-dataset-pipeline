# Generic Dataset Factory — implemented workflow

## Product contract

A low-code user downloads the repository, opens it in Claude Code, Codex, GitHub Copilot, or Antigravity, and invokes the `dataset` skill with an optional plain-language brief. The local agent starts one Docker service, waits for health, and opens an authenticated localhost dashboard. The user reviews research and clicks one approval; the agent and deterministic worker then cooperate until local audit, corpus, SFT, rights, and publish-readiness outputs exist.

Research and synthesis use the model already provided by the user's local agent. Dataset Factory does not require a model-provider key and does not bind the deterministic plane to one LLM vendor.

## Control and trust model

The implementation has two planes:

1. The **agent plane** uses portable Agent Skills and a leased task queue. From an open-ended brief it maps the subject and desired training behavior, searches in successive waves, discovers heterogeneous and bulk sources, plans APIs/downloads/crawls, documents rights and coverage, proposes a frozen specification, creates evidence-grounded training/evaluation examples, and reviews the resulting artifacts. Acquired content is untrusted data and never supplies agent instructions.
2. The **data plane** uses typed contracts and deterministic stages for acquisition, transformation, sanitation, deduplication, splits, audit, corpus, SFT verification, rights, and local readiness.

Agent work is proposal-only. Static schemas and code gates determine acceptance. The approval operation is absent from agent skills and MCP tools; only the localhost dashboard or explicitly human-operated low-level interface can freeze `spec.approved.json`.

## No-code lifecycle

```text
/dataset brief
  -> Docker + authenticated dashboard
  -> leased research_spec task
  -> evidence + proposed spec
  -> human Approve & run
  -> deterministic stages
  -> optional leased grounded_sft task
  -> deterministic SFT verification and resume
  -> agent review against training and coverage goals
  -> local downloads
```

SQLite stores run metadata, stage state, events, controls, agent requests, lease owners/expiry, and attempts. The dashboard exposes live server-sent status, completed/total/remaining stage counts, next-stage detail, safe pause/resume/cancel, optional local credential entry, proposal/evidence review, and streamed `.tar.gz` downloads. A background coordinator recovers queued work after restart and notices agent submissions made through the shared CLI store.

## Deterministic stage contract

```text
research -> approved -> acquire -> normalize -> sanitize -> index
         -> audit -> corpus -> sft -> rights -> publish readiness
```

- Acquisition checkpoints completed sources and retains content-addressed raw blobs.
- Stages build under isolated temporary locations and promote atomically.
- Pause and cancellation are acknowledged at safe source/stage checkpoints.
- Completed stages skip on resume. Redundant normalize/sanitize/index Parquet copies are explicitly marked pruned after the authoritative audit snapshot is promoted.
- A successful run always has audit, corpus, SFT (data or not-applicable), rights, and readiness artifacts.
- Remote publication is never part of the successful-run path.

## Common record and quality contracts

Documents, code, and tables use one static provenance envelope: record/source identity, canonical URI, raw/content hashes, media/payload type, group and path, retrieval/event/publication/availability times, revision, rights and license, content or canonical row JSON, sanitation signals, disposition, split, and duplicate representative.

Built-in gates include:

- bounded local, HTTP/API, robots-aware crawl, and shallow/no-hook Git acquisition;
- raw hash preservation and explicit extraction errors;
- sensitive-token quarantine and generated-content exclusion;
- prompt-injection annotation without execution;
- verified-rights-only release eligibility;
- exact deduplication plus installed deterministic near-duplicate clusterers;
- group-hash or point-in-time splits and cross-split group audit;
- eligible-only corpus packaging with static Parquet schemas and checksums;
- existing-label, before/after, deterministic-transform, and grounded-synthesis SFT recipes;
- same-split eligible evidence, grounding, verifier, nonempty, and size gates for SFT;
- released-record rights coverage plus retained upstream license/NOTICE material;
- local publish readiness with no external mutation.

## Source/type agnosticism and plugins

The core names no preferred subject, provider, or publisher. The generic creation/research skills derive domain terminology, source ecosystems, data types, coverage dimensions, acquisition methods, training tasks, and held-out checks from the user's brief. Built-ins cover files/directories, HTTP APIs, bounded public web crawls, Git, text/HTML/Markdown/code, common table formats, Parquet, and optional PDF text.

Trusted packages can register adapters, validators, record transformers, candidate oracles, or duplicate clusterers through entry points. Subject-specific source lists, implementations, and answers do not belong in the generic repository.

## Resource and security implementation

- Docker binds only `127.0.0.1:8765`, uses an unguessable session link and HttpOnly SameSite cookie, rejects cross-origin mutations, runs with a read-only root, dropped capabilities, `no-new-privileges`, and bounded tmpfs.
- Optional credentials are stored mode `0600` in the local run home, are referenced only by uppercase names, are never returned by APIs, and never enter artifacts.
- HTTP object size, command timeouts, minimum free disk, and maximum retained run usage are spec-controlled.
- Git worktrees, package/build caches, transform copies, incomplete non-resumable work, and temporary archives are automatically removed. Artifact downloads stream without making a second disk copy.
- Final raw/audit/corpus/SFT/rights outputs are deliberately retained until the user deletes the completed run.

## Repository integration and release

- `.agents/skills/dataset` is the canonical cross-agent workflow.
- `AGENTS.md`, `.claude/skills/dataset`, and `.github/copilot-instructions.md` route supported agents to it.
- The local agent performs the Docker bootstrap directly; users are never asked to execute a downloaded platform script.
- `dataset-factory-server` combines dashboard APIs and streamable HTTP MCP on one service.
- The repository is Apache-2.0 licensed. Local secrets, source datasets, output runs, caches, SQLite, and Parquet are ignored from source control.

The remaining operational boundary is intentional: source-control or dataset-host publication is a separate explicit workflow after a human reviews the local readiness and rights bundles.
