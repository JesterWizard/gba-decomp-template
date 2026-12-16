#!/usr/bin/env python3
"""Rank already-matched functions by how closely their retail asm resembles a target.

The fastest matches this project has seen came from copying a matched sibling with
near-identical asm and editing only the differing spots (sub_080E3574 from
sub_080E3764, sub_080B3A0C from sub_080B3AE0, sub_080E0DDC from sub_080E0EA4 +
sub_080E0CB8). This finds those siblings.

Similarity is a difflib ratio over a normalised instruction stream:
  - shape:    mnemonic + operands with registers -> R and immediates -> #
              (finds same-structure code regardless of register/constant choice)
  - mnemonic: mnemonics only (looser)
Only semantically matched functions (analysis/matched.json kind == "semantic") are
candidates. Per-function disassembly is cached in build/sibling_cache.json.

    python3 tools/decomp/find_siblings.py sub_0806EA1C            # top 5
    python3 tools/decomp/find_siblings.py sub_0806EA1C -n 10 --size-tol 0.6
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

from asm_bytes import addr_from_name, retail_bytes  # noqa: E402
from insn_diff import disasm  # noqa: E402
import match_function as mf  # noqa: E402

CACHE = ROOT / "build" / "sibling_cache.json"
MATCHED = ROOT / "analysis" / "matched.json"

_REG = re.compile(r"\b(r\d+|sl|fp|ip|sp|lr|pc)\b")
_IMM = re.compile(r"#-?(0x[0-9a-f]+|\d+)")
_REL = re.compile(r"<\+0x[0-9a-f]+>")
_ABS = re.compile(r"\b0x[0-9a-f]+\b")


def _shape(text: str) -> str:
    text = text.split("@")[0].strip()
    text = _REL.sub("L", text)
    text = _IMM.sub("#", text)
    text = _ABS.sub("A", text)
    return _REG.sub("R", text)


def _streams(name: str) -> tuple[int, list[str], list[str]]:
    size = mf.reference_size(name)
    rows = disasm(retail_bytes(name, size), addr_from_name(name))
    shapes = [_shape(t) for _, _, t in rows]
    mnems = [s.split(" ")[0] for s in shapes]
    return size, shapes, mnems


def _load_cache() -> dict:
    try:
        return json.loads(CACHE.read_text())
    except (OSError, ValueError):
        return {}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("function")
    ap.add_argument("-n", type=int, default=5, help="how many siblings to print")
    ap.add_argument("--size-tol", type=float, default=0.5,
                    help="only consider candidates within this fraction of the target size (default 0.5 = 50%%..150%%)")
    args = ap.parse_args()

    tsize, tshape, tmn = _streams(args.function)
    funcs = json.loads(MATCHED.read_text())["functions"]
    cands = [f for f in funcs if f.get("kind") == "semantic" and f["name"] != args.function]

    cache = _load_cache()
    dirty = False
    results = []
    lo, hi = tsize * (1 - args.size_tol), tsize * (1 + args.size_tol)
    for f in cands:
        name = f["name"]
        ent = cache.get(name)
        if ent is None:
            try:
                size, shapes, mnems = _streams(name)
            except (FileNotFoundError, ValueError, OSError):
                continue
            ent = cache[name] = {"size": size, "shape": shapes, "mn": mnems}
            dirty = True
        if not (lo <= ent["size"] <= hi):
            continue
        shape_r = difflib.SequenceMatcher(None, tshape, ent["shape"], autojunk=False).ratio()
        mn_r = difflib.SequenceMatcher(None, tmn, ent["mn"], autojunk=False).ratio()
        results.append((shape_r, mn_r, name, ent["size"], f.get("src", "")))

    if dirty:
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(cache))

    results.sort(reverse=True)
    print(f"{args.function}: {tsize} bytes, {len(tshape)} insns")
    print(f"{'shape':>6} {'mnem':>6} {'size':>5}  function       source")
    for shape_r, mn_r, name, size, src in results[: args.n]:
        print(f"{shape_r:6.2f} {mn_r:6.2f} {size:5d}  {name}  {src}")
    if results and results[0][0] >= 0.85:
        print("\nTop sibling is a strong candidate: copy it and edit only the differing spots.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
