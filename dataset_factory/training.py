from __future__ import annotations

import difflib
from typing import Any


def changed_line_stats(before: str, after: str) -> dict[str, Any]:
    """Compute tokenizer-independent edit-density metrics for any text pair."""
    before_lines = before.splitlines()
    after_lines = after.splitlines()
    matcher = difflib.SequenceMatcher(a=before_lines, b=after_lines, autojunk=False)
    changed_before = changed_after = 0
    for tag, left_start, left_end, right_start, right_end in matcher.get_opcodes():
        if tag == "equal":
            continue
        changed_before += left_end - left_start
        changed_after += right_end - right_start
    denominator = max(len(before_lines), len(after_lines), 1)
    return {
        "before_line_count": len(before_lines),
        "after_line_count": len(after_lines),
        "changed_before_lines": changed_before,
        "changed_after_lines": changed_after,
        "changed_line_fraction": max(changed_before, changed_after) / denominator,
    }


def focused_text_edits(before: str, after: str, context: int) -> list[tuple[str, str]]:
    """Return deterministic, merged before/after edit windows with nearby context."""
    before_lines = before.splitlines(keepends=True)
    after_lines = after.splitlines(keepends=True)
    matcher = difflib.SequenceMatcher(a=before_lines, b=after_lines, autojunk=False)
    windows: list[list[int]] = []
    for tag, left_start, left_end, right_start, right_end in matcher.get_opcodes():
        if tag == "equal":
            continue
        window = [
            max(0, left_start - context),
            min(len(before_lines), left_end + context),
            max(0, right_start - context),
            min(len(after_lines), right_end + context),
        ]
        if windows and window[0] <= windows[-1][1] and window[2] <= windows[-1][3]:
            windows[-1][1] = max(windows[-1][1], window[1])
            windows[-1][3] = max(windows[-1][3], window[3])
        else:
            windows.append(window)
    return [
        ("".join(before_lines[left_start:left_end]), "".join(after_lines[right_start:right_end]))
        for left_start, left_end, right_start, right_end in windows
    ]
