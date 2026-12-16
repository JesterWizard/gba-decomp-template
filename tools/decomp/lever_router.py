#!/usr/bin/env python3
"""Route a diff signature to the levers that fixed that signature before.

Two functions rarely share a body, but they very often share a *failure*:
six extra `mov rX,rY` copies (regmove), a `str [sp]` spill (value not
callee-saved), `lsls/lsrs` noise (mode/truncation), a hoisted pool load
(gcse/PRE), or shifted branch targets (CFG/layout).  The fix is the same each
time, so classify the diff and quote the ledger entries for that class.

    python3 tools/decomp/lever_router.py sub_080945B8
    python3 tools/decomp/lever_router.py sub_080945B8 build/round71/.../best.c
    python3 tools/decomp/lever_router.py --batch      # classify all parked seeds
    python3 tools/decomp/lever_router.py --grep copy  # ledger search

`--batch` writes `docs/decomp-signatures.md`: the dispatch list grouped by
signature, so one worker can take every function that needs the same lever.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "decomp"))

import match_function as mf  # noqa: E402
from insn_diff import disasm  # noqa: E402
import harvest_results  # noqa: E402

REG_RE = re.compile(r"\br(?:1[0-5]|[0-9]|ip|sp|lr|pc|8|9)\b")
IMM_RE = re.compile(r"#-?0x[0-9a-f]+|#-?\d+")
SHIFT_RE = re.compile(r"\b(lsls?|lsrs?|asrs?)\b")
BRANCH_RE = re.compile(r"^b[a-z]*\b")
COPY_RE = re.compile(r"^(movs?|adds?)\s+r\w+\s*,\s*r\w+\s*(,\s*#0)?$")


def norm_regs(text: str) -> str:
    return REG_RE.sub("rX", text)


def mnem(text: str) -> str:
    return text.split()[0] if text else ""


def classify(got: str, want: str) -> str:
    """Feature label for one differing instruction pair ('' when identical)."""
    if got == want:
        return ""
    if norm_regs(got) == norm_regs(want):
        return "regrename"
    gm, wm = mnem(got), mnem(want)
    if not got:
        gm = ""
    if not want:
        wm = ""
    if (COPY_RE.match(got) and not COPY_RE.match(want)) or (COPY_RE.match(want) and not COPY_RE.match(got)):
        return "copy"
    if "[sp" in got or "[sp" in want:
        return "spill"
    if SHIFT_RE.search(got) or SHIFT_RE.search(want) or gm in ("sxtb", "uxtb", "sxth", "uxth") or wm in (
        "sxtb", "uxtb", "sxth", "uxth"
    ):
        return "mode"
    if BRANCH_RE.match(gm) or BRANCH_RE.match(wm):
        return "layout"
    if gm == wm:
        if IMM_RE.findall(got) != IMM_RE.findall(want):
            return "immediate"
        return "operand"
    if {"ldr", "str"} & {gm, wm}:
        return "memory"
    return "opcode"


BUCKET_FOR = {
    "regrename": "Register allocation / priority",
    "copy": "Register allocation / priority",
    "spill": "Call / argument / prologue shape",
    "mode": "Type width / mode forcing",
    "layout": "Loops / givs / strength reduction",
    "memory": "CSE / GCSE / combine",
    "immediate": "Addressing / offsets / immediates",
    "operand": "Addressing / offsets / immediates",
    "opcode": "Other shapes",
}

ADVICE = {
    "regrename": "pure allocation: change live-range/priority shape (pointer locals, do{}while(0), per-block locals), not logic",
    "copy": "extra/missing `mov rX,rY` copy: regmove picked a different source -> narrow the value (HImode/QImode) or reorder the expression",
    "spill": "value spilled to [sp]: it is not callee-saved -> hoist it into a pointer local or reorder so the call does not cross its live range",
    "mode": "shift/sign-extension difference: (s64) index cast -> QImode SUBREG, or in-loop (u16) re-truncation, or s16/u16/u8 field type",
    "layout": "branch targets/length differ: CFG shape -> do{}while(0) weighting, split a statement, or move the increment to the end of the body",
    "memory": "load/store placement differs: gcse/PRE hoist -> bump pointer at end of body, use a pre-shifted index, or split the base local",
    "immediate": "immediate differs: mask/shift width or offset staging -> literal mask, u32 staging local",
    "operand": "operand order differs: fresh-target add or put the index inside the pointer expression",
    "opcode": "opcode substitution: see the differencing lines",
}

#: Only quote ledger entries that actually talk about the feature.
FEATURE_KEYWORDS = {
    "regrename": r"(register|alloc|priority|regmove|colour|color|allocno|live|pseudo)",
    "copy": r"(copy|mov |adds|regmove|dest|source|throughput|dup)",
    "spill": r"(spill|\[sp|stack|callee|saved)",
    "mode": r"(qimode|himode|simode|s64|u16|s16|u8|s8|truncat|re-?trunc|shift|lsls|lsrs|asrs|subreg|mode)",
    "layout": r"(loop|do \{|while|branch|cfg|depth|weight|layout|block)",
    "memory": r"(hoist|pre\b|gcse|ldr|load|base|pool|pointer|address)",
    "immediate": r"(mask|shift|offset|immediate|literal|constant|stride|0x)",
    "operand": r"(operand|order|commut|adds|fresh|target|index)",
}


def align(got: bytes, want: bytes, addr: int) -> tuple[Counter, list[str]]:
    g = [t for _, _, t in disasm(got, addr)]
    w = [t for _, _, t in disasm(want, addr)]
    import difflib

    sm = difflib.SequenceMatcher(None, [norm_regs(t) for t in g], [norm_regs(t) for t in w], autojunk=False)
    counts: Counter = Counter()
    lines: list[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        for k in range(max(i2 - i1, j2 - j1)):
            a = g[i1 + k] if i1 + k < i2 else ""
            b = w[j1 + k] if j1 + k < j2 else ""
            feats = [f for f in (classify(a, b),) if f]
            for f in feats:
                counts[f] += 1
            if len(lines) < 40:
                lines.append(f"  {tag:8s} {a or '-':42s} | {b or '-'}")
    return counts, lines


def literal_mismatches(got: bytes, want: bytes) -> list[tuple[int, int, int]]:
    """Pool/constant words that differ — the cheapest diffs to fix in source.

    Both `sub_0803B8A0` literals (0x5DB threshold, 0x123B final argument) were
    found this way after hundreds of shape variants failed.
    """
    out: list[tuple[int, int, int]] = []
    n = min(len(got), len(want)) // 4 * 4
    for off in range(0, n, 4):
        w = int.from_bytes(want[off : off + 4], "little")
        g = int.from_bytes(got[off : off + 4], "little")
        if w == g:
            continue
        if (w >> 24) in (0x08, 0x09, 0x02, 0x03, 0x06, 0x07) or w < 0x10000 or g < 0x10000:
            out.append((off, w, g))
    return out[:16]


def route(fn: str, candidate: Path | None, show_lines: bool = True) -> dict | None:
    src = candidate or (ROOT / "src" / "decompiled" / f"{fn}.c")
    if not src.is_file():
        return None
    try:
        got, want, info = mf.compile_and_score(fn, src)
    except Exception:  # noqa: BLE001
        return None
    addr = int(fn.replace("sub_", ""), 16)
    counts, lines = align(got, want, addr)
    return {"function": fn, "source": str(src.relative_to(ROOT)), "info": info,
            "counts": dict(counts), "lines": lines,
            "literals": literal_mismatches(got, want)}


def report(row: dict, entries: list[dict]) -> str:
    info = row["info"]
    counts: dict[str, int] = row["counts"]
    out = [
        f"{row['function']}: {info['score']} [{info['status']}] "
        f"retail {info['retail_bytes']} B / compiled {info['compiled_bytes']} B",
    ]
    lits = row.get("literals") or []
    lit_lines: list[str] = []
    if lits:
        lit_lines = ["\n  literal/pool mismatches (check source constants FIRST):"]
        for off, w, g in lits[:5]:
            lit_lines.append(f"    +{off:#05x}  retail {w:#010x}  compiled {g:#010x}")
    if not counts:
        return "\n".join(out + ["  no instruction-level differences (pool/reloc words only)"] + lit_lines)
    ordered = sorted(counts.items(), key=lambda kv: -kv[1])
    out.append("  signature: " + ", ".join(f"{k} x{v}" for k, v in ordered))
    out.extend(lit_lines)
    for feat, n in ordered[:3]:
        bucket = BUCKET_FOR.get(feat, "Other shapes")
        out.append(f"\n  [{feat} x{n}] {ADVICE.get(feat, '')}")
        pat = re.compile(FEATURE_KEYWORDS.get(feat, r"."), re.I)
        picks = [
            m for e in entries if e.get("status") == "match"
            for m in e["mechanisms"]
            if harvest_results.bucket_of(m) == bucket or pat.search(m)
        ]
        picks = [m for m in picks if pat.search(m)]
        seen = set()
        shown = 0
        for mech in reversed(picks):
            key = mech[:80]
            if key in seen:
                continue
            seen.add(key)
            out.append(f"    - {mech[:260]}")
            shown += 1
            if shown == 3:
                break
    if row.get("lines"):
        out.append("\n  differing instructions:")
        out.extend(row["lines"][:16])
    return "\n".join(out)


def summary(fn: str, candidate: Path | None = None) -> str:
    """Compact signature + advice block for a worker brief."""
    row = route(fn, candidate, show_lines=False)
    if row is None:
        return ""
    info = row["info"]
    counts: dict[str, int] = row["counts"]
    lines = [
        "## Diff signature",
        "",
        f"`{info['score']}` [{info['status']}] — "
        + (", ".join(f"{k} x{v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])) or "no instruction diffs"),
        "",
    ]
    for feat, n in sorted(counts.items(), key=lambda kv: -kv[1])[:2]:
        lines.append(f"- **{feat} x{n}** — {ADVICE.get(feat, '')}")
    lits = row.get("literals") or []
    if lits:
        lines.append("- **literal mismatches**: " + ", ".join(
            f"+{off:#05x} {w:#x}->{g:#x}" for off, w, g in lits[:4]
        ) + " — check these source constants first")
    lines.append("")
    lines.append("Full classification: `python3 tools/decomp/lever_router.py " + fn + "`.")
    return "\n".join(lines)


def batch(entries: list[dict]) -> int:
    seeds = sorted((ROOT / "src" / "decompiled").glob("sub_*.c"))
    try:
        import progress

        remaining = {name for name, _score, _status, _size in progress._remaining_unmatched()}
        seeds = [p for p in seeds if p.stem in remaining]
    except Exception:  # noqa: BLE001
        pass
    rows: list[dict] = []

    def work(path: Path):
        return route(path.stem, path, show_lines=False)

    with ThreadPoolExecutor(max_workers=8) as pool:
        for i, row in enumerate(pool.map(work, seeds), 1):
            if row:
                rows.append(row)
            if i % 20 == 0:
                print(f"  {i}/{len(seeds)}", flush=True)

    def dominant(r: dict) -> str:
        counts = r["counts"]
        return max(counts, key=counts.get) if counts else "none"

    rows.sort(key=lambda r: (-r["info"]["pct"], r["function"]))
    by_feat: dict[str, list[dict]] = {}
    for r in rows:
        by_feat.setdefault(dominant(r), []).append(r)

    doc = ROOT / "docs" / "decomp-signatures.md"
    lines = [
        "# Diff signatures of parked seeds",
        "",
        "Generated by `lever_router.py --batch`. Each function is grouped by its",
        "dominant diff signature, so one worker can take a whole group and apply the",
        "same lever (see `docs/lessons/lever-ledger.md`).",
        "",
    ]
    for feat, group in sorted(by_feat.items(), key=lambda kv: -len(kv[1])):
        lines.append(f"## {feat} ({len(group)})")
        lines.append("")
        lines.append(ADVICE.get(feat, ""))
        lines.append("")
        lines.append("| function | score | bytes |")
        lines.append("|---|---|---|")
        for r in group:
            lines.append(f"| `{r['function']}` | {r['info']['score']} | {r['info']['retail_bytes']} |")
        lines.append("")
        print(f"{feat:10s} {len(group):3d}  " + " ".join(r["function"] for r in group[:8]))
    doc.write_text("\n".join(lines))
    print(f"\nwrote {doc.relative_to(ROOT)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("function", nargs="?")
    ap.add_argument("candidate", nargs="?", help="optional C file (defaults to src/decompiled/<fn>.c)")
    ap.add_argument("--batch", action="store_true", help="classify every parked seed")
    ap.add_argument("--grep", help="search the lever ledger instead")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    entries = harvest_results.load()

    if args.grep:
        pat = re.compile(args.grep, re.I)
        for e in entries:
            for mech in e["mechanisms"]:
                if pat.search(mech):
                    print(f"{e['function']} ({e['score']}): {mech[:400]}")
        return 0

    if args.batch:
        return batch(entries)

    if not args.function:
        ap.error("name a function, or pass --batch/--grep")
    row = route(args.function, Path(args.candidate) if args.candidate else None)
    if row is None:
        print(f"lever_router: cannot compile a candidate for {args.function}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(row, indent=1))
    else:
        print(report(row, entries))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
