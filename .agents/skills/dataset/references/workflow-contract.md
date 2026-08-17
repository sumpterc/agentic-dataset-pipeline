# Agent workflow contract

All exchange files are UTF-8 JSON objects. Write them under `.dataset-factory/` on the host; the container sees that directory as `/exchange`.

## Research result

```json
{
  "evidence": [
    {
      "query": "how the candidate was found",
      "source_uri": "https://canonical.example/data",
      "claims": ["short source-backed claim"],
      "selection_reason": "why this source fits the neutral criteria",
      "rights_evidence_uri": "https://canonical.example/license",
      "risk_flags": [],
      "metadata": {}
    }
  ],
  "specification": {}
}
```

The `specification` must follow `skills/research-dataset/references/specification.md`. Every material candidate should have evidence. Do not invent a rights identifier, timestamp, URI, or source capability.

## Grounded SFT result

```json
{
  "candidates": [
    {
      "system_prompt": "",
      "instruction": "A useful task grounded in the evidence",
      "input": "",
      "output": "An answer supported by the evidence records",
      "evidence_record_ids": ["record-id-from-eligible-records"],
      "grounded": true,
      "verifier_passed": true,
      "oracle": {"name": "optional-installed-oracle", "request": {}},
      "evaluation": {
        "evaluation_id": "optional-stable-id",
        "prompt": "Held-out prompt distinct from instruction",
        "expected": "Expected behavior",
        "required_facts": []
      },
      "generator_metadata": {
        "method": "local-agent-grounded-synthesis"
      }
    }
  ]
}
```

Use only eligible record IDs from one split per candidate. `grounded` and `verifier_passed` are assertions subject to deterministic rejection; set them true only after checking the output against every cited record.

## Submission

```text
docker compose exec -T dataset-factory dataset-factory workflow-submit RUN_ID REQUEST_ID /exchange/result.json
```

The response is `awaiting_human`, `queued`, or `complete`. Delete or overwrite exchange files after use; never store credentials in them.
