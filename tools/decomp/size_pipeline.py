#!/usr/bin/env python3
"""Diagnose a SIZE-mismatched draft: what is structurally missing, and from where
to copy it.

A SIZE draft (compiled length != retail) is not a tuning job. Its instruction
stream differs in *content*, so the useful questions are:

  1. Which instructions/opcodes does retail have that the draft doesn't? A
     multiset difference over mnemonics points straight at a missing code path
     ("retail has 3 more bl and 2 more ldrh" -> a whole loop/branch is absent).
  2. Which already-matched function has the closest shape? Copying that
     sibling's data-access idioms is the known fast path to a first draft
     (sub_080E3574 from sub_080E3764, sub_080B3A0C from sub_080B3AE0, ...).
  3. Where do the streams first diverge, so the worker knows where to start
     reading?

Usage:
    python3 tools/decomp/size_pipeline.py sub_0802E380
    python3 tools/decomp/size_pipeline.py --all          # every SIZE draft
    python3 tools/decomp/size_pipeline.py sub_0802E380 --json out.json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from asm_bytes import addr_from_name  # noqa: E402
from insn_diff import disasm  # noqa: E402
from match_function import compile_and_score  # noqa: E402

# Opcodes whose presence/absence is a strong structural signal.
_INTERESTING = {"bl", "ldr", "ldrh", "ldrb", "str", "strh", "strb", "muls",
                "lsrs", "lsls", "asrs", "ands", "orrs", "eors", "cmp",
                "adds", "subs", "movs"}


def _mnemonics(data: bytes, addr: int) -> list[str]:
    out = []
    for _, _, text in disasm(data, addr):
        out.append(text.split()[0] if text.split() else "?")
    return out


def _first_divergence(got: bytes, want: bytes, addr: int) -> int | None:
    g, w = _mnemonics(got, addr), _mnemonics(want, addr)
    for i in range(min(len(g), len(w))):
        if g[i] != w[i]:
            rows = disasm(want, addr)
            return rows[i][0] if i < len(rows) else None
    if len(g) != len(w):
        rows = disasm(want, addr)
        i = min(len(g), len(w))
        return rows[i][0] if i < len(rows) else None
    return None


def analyse(fn: str, siblings: int = 3) -> dict:
    path = ROOT / "src" / "decompiled" / f"{fn}.c"
    info: dict = {"fn": fn}
    try:
        got, want, _ = compile_and_score(fn, path)
    except Exception as exc:  # noqa: BLE001
        info.update(error=str(exc).splitlines()[0][:120])
        return info
    addr = addr_from_name(fn)
    g, w = _mnemonics(got, addr), _mnemonics(want, addr)
    info.update(size=f"{len(got)}/{len(want)}", delta=len(got) - len(want),
                insns=f"{len(g)}/{len(w)}")

    cg, cw = Counter(g), Counter(w)
    missing = {k: v for k, v in (cw - cg).items() if k in _INTERESTING}
    extra = {k: v for k, v in (cg - cw).items() if k in _INTERESTING}
    info["missing"] = dict(sorted(missing.items(), key=lambda kv: -kv[1]))
    info["extra"] = dict(sorted(extra.items(), key=lambda kv: -kv[1]))
    info["diverge_at"] = _first_divergence(got, want, addr)

    try:
        import difflib

        import find_siblings as fs  # noqa: E402

        tsize, tshape, tmn = fs._streams(fn)
        funcs = json.loads(fs.MATCHED.read_text())["functions"]
        cands = [f for f in funcs
                 if f.get("kind") == "semantic" and f["name"] != fn]
        cache = fs._load_cache()
        lo, hi = tsize * 0.5, tsize * 1.5
        ranked = []
        for f in cands:
            name = f["name"]
            ent = cache.get(name)
            if ent is None:
                try:
                    size, shapes, mnems = fs._streams(name)
                except (FileNotFoundError, ValueError, OSError):
                    continue
                ent = {"size": size, "shape": shapes, "mn": mnems}
            if not (lo <= ent["size"] <= hi):
                continue
            shape_r = difflib.SequenceMatcher(
                None, tshape, ent["shape"], autojunk=False).ratio()
            ranked.append((shape_r, name, ent["size"], f.get("src", "")))
        ranked.sort(reverse=True)
        info["siblings"] = [{"fn": n, "shape": round(r, 2), "size": s, "src": src}
                            for r, n, s, src in ranked[:siblings]]
    except Exception:  # noqa: BLE001
        pass
    return info


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("fns", nargs="*")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--json", default="")
    ap.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args()

    if a.all or not a.fns:
        tri = ROOT / "build" / "triage.json"
        if tri.is_file():
            rows = json.loads(tri.read_text())
            fns = [r["fn"] for r in rows if r["cls"] == "SIZE"]
        else:
            fns = sorted(p.stem for p in (ROOT / "src/decompiled").glob("sub_*.c"))
    else:
        fns = a.fns

    with ThreadPoolExecutor(a.jobs) as ex:
        out = list(ex.map(analyse, fns))

    out.sort(key=lambda r: abs(r.get("delta", 9999)))
    printed = 0
    for r in out:
        if a.json:
            continue
        if "error" in r:
            print(f"{r['fn']}  NOCOMPILE  {r['error']}")
            continue
        if r["delta"] == 0:
            continue
        miss = " ".join(f"+{k}x{v}" for k, v in list(r["missing"].items())[:5])
        extra = " ".join(f"-{k}x{v}" for k, v in list(r["extra"].items())[:5])
        sibs = " ".join(f"{s['fn']}({s['shape']})" for s in r.get("siblings", [])[:2])
        print(f"{r['fn']}  {r['size']:>12}  delta={r['delta']:+d}  diverge={'0x%x' % r['diverge_at'] if r['diverge_at'] is not None else '-'}")
        if miss:
            print(f"    retail-has-not-you: {miss}")
        if extra:
            print(f"    you-have-not-retail: {extra}")
        if sibs:
            print(f"    siblings: {sibs}")
        for s in r.get("siblings", [])[:1]:
            if s.get("src"):
                print(f"    copy shape from: {s['src']}")
        printed += 1

    if not a.json:
        print(f"\n{printed} SIZE draft(s) with a length delta")
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1) + "\n")
        print(f"wrote {a.json} ({len(out)} analysed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
