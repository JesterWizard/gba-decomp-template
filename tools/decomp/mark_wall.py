#!/usr/bin/env python3
"""Mark a function as a proven wall, so it stops consuming worker slots.

    python3 tools/decomp/mark_wall.py sub_08052490 "loop.c threshold: ..." --evidence build/round33/sub_08052490/RESULT.md

Adds/updates a `[[block]]` entry in docs/decomp-queue.toml, flips the `[[wip]]`
row's status, and regenerates docs/decomp-walls.md. `next_queue.py` already
excludes blocked functions from the pending list.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
QUEUE = ROOT / "docs" / "decomp-queue.toml"
WALLS = ROOT / "docs" / "decomp-walls.md"


def _blocks(text: str):
    return list(re.finditer(r"\[\[block\]\]\n((?:[^\[]|\[(?!\[))*?)(?=\n\[\[|\Z)", text, re.S))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("fn")
    ap.add_argument("reason")
    ap.add_argument("--evidence", default="")
    a = ap.parse_args()

    text = QUEUE.read_text()
    reason = a.reason.strip()
    if a.evidence:
        reason += f" (evidence: {a.evidence})"

    # Update an existing block entry.
    for m in _blocks(text):
        body = m.group(1)
        nm = re.search(r'name\s*=\s*"([^"]+)"', body)
        if nm and nm.group(1) == a.fn:
            text = text[:m.start(1)] + re.sub(r'reason\s*=\s*"[^"]*"', f'reason = "{reason}"', body, count=1) + text[m.end(1):]
            break
    else:
        text = text.rstrip() + f'\n\n[[block]]\nname = "{a.fn}"\nreason = "{reason}"\n'

    # Flip the wip row status/text so the queue report is unambiguous.
    for m in re.finditer(r"\[\[wip\]\]\n((?:[^\[]|\[(?!\[))*?)(?=\n\[\[|\Z)", text, re.S):
        body = m.group(1)
        nm = re.search(r'name\s*=\s*"([^"]+)"', body)
        if not nm or nm.group(1) != a.fn:
            continue
        new = re.sub(r'status\s*=\s*"[^"]*"', 'status = "blocked (proven wall)"', body, count=1)
        new = re.sub(r'next\s*=\s*"[^"]*"', f'next = "{reason}"', new, count=1)
        text = text[:m.start(1)] + new + text[m.end(1):]
        break

    QUEUE.write_text(text)

    blocks = []
    for m in _blocks(text):
        body = m.group(1)
        nm = re.search(r'name\s*=\s*"([^"]+)"', body)
        rs = re.search(r'reason\s*=\s*"([^"]*)"', body)
        if nm:
            blocks.append((nm.group(1), rs.group(1) if rs else ""))
    lines = ["# Proven walls", "",
             "Functions whose last diff is a compiler-internal decision that no C shape reaches.",
             "They are excluded from worker queues (`next_queue.py` reads the `[[block]]` list).",
             "Re-open only with new evidence (a compiler patch, a header/symbol change, or a new pass lever).",
             ""]
    for name, why in blocks:
        lines.append(f"- `{name}` — {why}")
    WALLS.write_text("\n".join(lines) + "\n")
    print(f"blocked {a.fn}; {len(blocks)} wall(s) in docs/decomp-walls.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
