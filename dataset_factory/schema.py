from __future__ import annotations

import pyarrow as pa


RECORD_SCHEMA = pa.schema(
    [
        ("record_id", pa.string()),
        ("source_id", pa.string()),
        ("source_uri", pa.string()),
        ("raw_sha256", pa.string()),
        ("content_sha256", pa.string()),
        ("media_type", pa.string()),
        ("payload_type", pa.string()),
        ("group_key", pa.string()),
        ("path", pa.string()),
        ("retrieved_at", pa.string()),
        ("event_time", pa.string()),
        ("published_at", pa.string()),
        ("available_at", pa.string()),
        ("revision_id", pa.string()),
        ("rights_status", pa.string()),
        ("license", pa.string()),
        ("size_bytes", pa.int64()),
        ("content", pa.string()),
        ("payload_json", pa.string()),
        ("metadata_json", pa.string()),
        ("extraction_errors", pa.list_(pa.string())),
        ("status", pa.string()),
        ("exclusion_reasons", pa.list_(pa.string())),
        ("sensitive_flags", pa.list_(pa.string())),
        ("untrusted_instruction_flags", pa.list_(pa.string())),
        ("generated_signals", pa.list_(pa.string())),
        ("split", pa.string()),
        ("split_bucket", pa.int32()),
        ("duplicate_of", pa.string()),
    ]
)


SFT_SCHEMA = pa.schema(
    [
        ("example_id", pa.string()),
        ("split", pa.string()),
        ("system_prompt", pa.string()),
        ("instruction", pa.string()),
        ("input", pa.string()),
        ("output", pa.string()),
        ("synthetic", pa.bool_()),
        ("recipe", pa.string()),
        ("evidence_record_ids", pa.list_(pa.string())),
        ("generator_metadata_json", pa.string()),
    ]
)


CHATML_SCHEMA = pa.schema(
    [
        ("example_id", pa.string()),
        ("split", pa.string()),
        (
            "messages",
            pa.list_(
                pa.struct(
                    [
                        ("role", pa.string()),
                        ("content", pa.string()),
                    ]
                )
            ),
        ),
        ("recipe", pa.string()),
        ("evidence_record_ids", pa.list_(pa.string())),
        ("generator_metadata_json", pa.string()),
    ]
)
