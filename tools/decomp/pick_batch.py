#!/usr/bin/env python3
"""Pick the next worker batches from *triageable* drafts only.

Why this exists: byte score is a poor selector. A batch picked by "closest score"
spends agents on drafts whose gap is a different instruction stream (a rewrite),
and can even hand out drafts that already match. This groups work so every agent
gets 5 functions that share a technique:

  REG_ONLY   same size, identical instruction stream after erasing registers ->
             purely an allocator-priority problem. One agent, pri.py + refs knobs.
  NEAR       same size, <= --max-diff differing instructions -> normal tuning.
  SIZE       different length -> needs a fresh draft from a matched sibling, not
             tuning; kept out of batches unless --allow-size.

Usage:
    python3 tools/decomp/pick_batch.py                     # print planned batches
    python3 tools/decomp/pick_batch.py --size 5 --batches 4
    python3 tools/decomp/pick_batch.py --allow-size        # include SIZE drafts
    python3 tools/decomp/pick_batch.py --json batches.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from triage_diff import classify  # noqa: E402


def insn_delta(row: dict) -> int:
    s = row.get("insns", "")
    if "-" in s:
        a, b = s.split("-", 1)
        if a.isdigit() and b.isdigit():
            return abs(int(a) - int(b))
    if "/" in s:
        a, b = s.split("/", 1)
        if a.isdigit() and b.isdigit():
            return int(b) - int(a)
    return 10**6


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("fns", nargs="*")
    ap.add_argument("--size", type=int, default=5)
    ap.add_argument("--batches", type=int, default=0, help="0 = all")
    ap.add_argument("--max-diff", type=int, default=8)
    ap.add_argument("--allow-size", action="store_true")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--json", default="")
    a = ap.parse_args()

    from concurrent.futures import ThreadPoolExecutor

    fns = a.fns or sorted(p.stem for p in (ROOT / "src/decompiled").glob("sub_*.c"))
    with ThreadPoolExecutor(a.jobs) as ex:
        rows = list(ex.map(classify, fns))

    matched = [r["fn"] for r in rows if r["cls"] == "MATCH"]
    reg = [r["fn"] for r in rows if r["cls"] == "REG_ONLY"]
    near = [r["fn"] for r in sorted(rows, key=insn_delta)
            if r["cls"] == "SAME_SIZE" and insn_delta(r) <= a.max_diff]
    size = [r["fn"] for r in rows if r["cls"] == "SIZE"]

    if matched:
        print(f"!! {len(matched)} draft(s) ALREADY MATCH — land them, do not assign:")
        print("   " + " ".join(matched) + "\n")

    plan: list[dict] = []

    def emit(kind: str, names: list[str], note: str) -> None:
        for i in range(0, len(names), a.size):
            plan.append({"kind": kind, "fns": names[i:i + a.size], "note": note})

    emit("REG_ONLY", reg, "allocator priority only: pri.py, refs knobs, no rewrite")
    emit("NEAR", near, f"tuning: <= {a.max_diff} differing instructions")
    if a.allow_size:
        emit("SIZE", size, "needs a fresh draft from a matched sibling shape")

    if a.batches:
        plan = plan[: a.batches]

    for n, batch in enumerate(plan, 1):
        print(f"batch {n}  [{batch['kind']}]  ({batch['note']})")
        print("   " + " ".join(batch["fns"]))

    skipped = len(size) if not a.allow_size else 0
    print(f"\nreachable: {len(reg) + len(near)}   "
          f"deferred SIZE: {skipped}   already matched: {len(matched)}")

    if a.json:
        Path(a.json).write_text(json.dumps(
            {"batches": plan, "already_matched": matched,
             "deferred_size": [] if a.allow_size else size}, indent=1) + "\n")
        print(f"wrote {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
