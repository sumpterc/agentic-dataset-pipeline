# Dataset specification contract

The proposed file is JSON with these required fields:

```json
{
  "spec_version": 2,
  "name": "dataset-name",
  "question": "The research question this snapshot answers",
  "intended_uses": ["training", "analysis"],
  "as_of": "2026-07-20T00:00:00Z",
  "publication_target": "private",
  "metadata": {
    "dataset_design": {
      "unit_of_observation": "What one record represents",
      "intended_model_behaviors": ["Behavior the dataset should teach or support"],
      "target_record_types": ["document", "table row", "grounded chat example"],
      "coverage_dimensions": ["geography", "time", "entity type", "source perspective"],
      "quality_targets": ["Measurable target or audit expectation"],
      "held_out_evaluations": ["Behavioral canary kept distinct from training"],
      "known_gaps": ["Known limitation at proposal time"]
    }
  },
  "sources": [
    {
      "uri": "https://example.org/data.jsonl",
      "source_kind": "auto",
      "payload_type": "auto",
      "group_key": "optional shared entity or repository key",
      "selection_reason": "Why this source meets the criteria",
      "rights": {
        "status": "verified",
        "license": "SPDX-or-clear-license-name",
        "evidence_uri": "https://example.org/license"
      },
      "options": {"max_bytes": 134217728}
    }
  ]
}
```

Optional `split` supports `group_hash` or `temporal`. A temporal split requires ISO-8601 `validation_after` and `test_after`; use it for point-in-time evaluation. Basis points must total 10,000.

Optional `sft.recipes` accepts `existing_labels`, `deterministic_pair`, `grounded_synthesis`, and `deterministic_transform`. The last recipe enables an installed deterministic transformer while retaining raw before/after provenance. Synthetic examples remain proposals until evidence and verifier gates pass.

New agent proposals should use `spec_version: 2`. Version 2 requires every `metadata.dataset_design` field shown above to be a non-empty list (except the singular unit of observation). These fields document agent judgment; deterministic stages remain authoritative for record acceptance.

For bounded public web collections, use `source_kind: crawl` and specify limits in source `options`: `allowed_domains`, `include_patterns`, `exclude_patterns`, `max_pages`, `max_depth`, `max_bytes`, `max_total_bytes`, `allow_query`, `request_delay_seconds`, and `timeout`. Robots enforcement is mandatory.

Optional `budget` supports `minimum_free_gib`, `maximum_scratch_gib`, `network_workers`, and `cpu_workers`. Set disk limits for any source that might expand materially.

HTTP credentials belong in the environment, never in the file:

```json
{"options": {"headers": {"Authorization": "env:PROVIDER_TOKEN"}}}
```
