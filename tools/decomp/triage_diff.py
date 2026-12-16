#!/usr/bin/env python3
"""Classify a parked draft's remaining diff by *kind*, not by byte score.

Byte score says how far a draft is; it does not say whether the gap is
mechanically reachable. A 40-byte gap made purely of register choices is a
numeric knob problem (debug compiler + pri.py, or a sweep); a 40-byte gap made
of different instructions is a rewrite and should not be handed to a worker.

Usage:
    python3 tools/decomp/triage_diff.py                 # every src/decompiled/sub_*.c
    python3 tools/decomp/triage_diff.py sub_0803DCE0 ...  # named only
    python3 tools/decomp/triage_diff.py --json out.json

Classes:
    REG_ONLY   same size; after normalising registers to rX the instruction
               streams are identical -> only allocator priority differs.
    SAME_SIZE  same size; real instruction differences remain.
    SIZE       different length.
    MATCH      already byte-identical.
    NOCOMPILE  draft does not build.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from insn_diff import disasm  # noqa: E402
from match_function import compile_and_score  # noqa: E402
from asm_bytes import addr_from_name  # noqa: E402

_REG = re.compile(r"\br(1[0-5]|[0-9])\b")
_IMM = re.compile(r"#0x[0-9a-f]+|#\d+")
_BRANCH = re.compile(r"<\+0x[0-9a-f]+>")


def _shape(data: bytes, addr: int) -> list[str]:
    """Instruction mnemonics with registers, immediates and targets erased."""
    out = []
    for _, _, text in disasm(data, addr):
        t = _REG.sub("rX", text)
        t = _IMM.sub("#I", t)
        t = _BRANCH.sub("<+B>", t)
        out.append(t)
    return out


def classify(fn: str) -> dict:
    path = ROOT / "src" / "decompiled" / f"{fn}.c"
    info: dict = {"fn": fn}
    try:
        got, want, score = compile_and_score(fn, path)
    except Exception as exc:  # noqa: BLE001
        info.update(cls="NOCOMPILE", why=str(exc).splitlines()[0][:120])
        return info
    info["size"] = f"{len(got)}/{len(want)}"
    if got == want:
        info["cls"] = "MATCH"
        return info
    addr = addr_from_name(fn)
    g, w = _shape(got, addr), _shape(want, addr)
    if len(got) == len(want):
        same_insns = sum(1 for a, b in zip(g, w) if a == b)
        info["insns"] = f"{same_insns}/{len(w)}"
        info["cls"] = "REG_ONLY" if g == w else "SAME_SIZE"
    else:
        diff = abs(len(got) - len(want))
        info["cls"] = "SIZE"
        info["gap"] = diff
        info["insns"] = f"{len(g)}-{len(w)}"
    return info


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("fns", nargs="*")
    ap.add_argument("--json", default="")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--only", default="", help="restrict output to one class")
    a = ap.parse_args()

    fns = a.fns or sorted(p.stem for p in (ROOT / "src/decompiled").glob("sub_*.c"))
    with ThreadPoolExecutor(a.jobs) as ex:
        rows = list(ex.map(classify, fns))

    order = {"MATCH": 0, "REG_ONLY": 1, "SAME_SIZE": 2, "SIZE": 3, "NOCOMPILE": 4}
    rows.sort(key=lambda r: (order[r["cls"]], r.get("gap", 0), r["fn"]))
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["cls"]] = counts.get(r["cls"], 0) + 1

    print(f"=== triage of {len(rows)} draft(s) ===")
    for k in sorted(counts, key=lambda c: order[c]):
        print(f"  {k:<10}{counts[k]:>5}")
    print()
    for r in rows:
        if a.only and r["cls"] != a.only:
            continue
        extra = r.get("insns", "")
        gap = f"gap={r['gap']}" if "gap" in r else ""
        print(f"  {r['fn']}  {r['cls']:<10} {r.get('size',''):<12} {extra:<12} {gap}")

    if a.json:
        Path(a.json).write_text(json.dumps(rows, indent=1) + "\n")
        print(f"\nwrote {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
