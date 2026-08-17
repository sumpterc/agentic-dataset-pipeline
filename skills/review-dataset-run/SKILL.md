---
name: review-dataset-run
description: Review a Dataset Factory run for reproducibility and release readiness. Use when an agent must interpret stage status, audit and rights reports, corpus and SFT manifests, resource behavior, or blockers before a human publishes artifacts.
---

# Review Dataset Run

Review evidence and immutable artifacts; do not publish or approve on the user's behalf.

## Review order

1. Confirm `spec.approved.json` matches the stored approved SHA-256 and the reported run question/as-of date. Read `metadata.dataset_design`, intended model behaviors, coverage targets, known gaps, and evaluation plan.
2. Check every deterministic stage is complete or explicitly `awaiting_agent`. A pending optional SFT request does not invalidate an otherwise ready corpus, but it must be disclosed.
3. Read `audit-report.json`. Require no eligible sensitive findings, no eligible unverified-rights records, correct content hashes, valid duplicate targets, and no group split leakage.
4. Read `rights-report.json`. Report unverified source coverage even when all such records were quarantined. Distinguish corpus redistribution rights from SFT rights.
5. Compare corpus manifest counts with audit eligible counts and inspect every split. Measure source/type, geography, entity, and temporal coverage against the approved targets; identify volume domination by a single easy source. For temporal work, verify cutoffs against `available_at`.
6. Read `sft-audit.json` or `not-applicable.json`. Require evidence IDs, one inherited split per example, successful grounding flags for synthetic examples, a separate rejection count, task/recipe balance, and a held-out evaluation inventory matching the intended model behaviors.
7. Check stage artifact hashes, raw byte/object counts, scratch limits, failed/resumed stages, and leftover temporary files.
8. Read `publish-readiness.json`. Explain why it is ready or blocked and name any residual limitations. If the artifacts are valid but cannot support the intended training behavior, mark them not ready for that intended use and propose a revised research/source design. Remote publication is a separate explicit action.

## Report format

Lead with one of: `ready`, `ready with disclosed limitations`, or `not ready`. Then list release artifacts, record and split counts, SFT status, rights coverage, reproducibility details, blockers, and the smallest safe next action.

Never call a dataset “fully clean,” “complete,” or “safe for all uses.” Readiness applies only to the approved spec, declared gates, and intended uses.
