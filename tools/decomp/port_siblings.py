#!/usr/bin/env python3
"""Port a matched sibling to a near-identical unmatched function.

Families and twins account for most of the fast matches: `sub_0803711C` from
`sub_08034230`, `sub_080D4984`/`sub_080C195C`, `sub_08053D34` from its twin,
`sub_080366A0` from `sub_0803675C`, and so on. This tool packages that reuse:

* ranks matched siblings by instruction-shape similarity (same metric as
  `find_siblings.py`);
* for a close sibling, prints the exact differing instructions and constants;
* optionally scaffolds `best.c` from the matched source, renaming the function
  and substituting the differing immediates.

    python3 tools/decomp/port_siblings.py sub_0803B6E4
    python3 tools/decomp/port_siblings.py sub_0803B6E4 --write build/port/sub_0803B6E4
    python3 tools/decomp/port_siblings.py sub_0803B6E4 --write DIR --score

The scaffold is a heuristic starting point, never an integrated match: always
score it with `match_function.py --insn`.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

from asm_bytes import addr_from_name, retail_bytes  # noqa: E402
from insn_diff import disasm  # noqa: E402
import find_siblings as fs  # noqa: E402
import match_function as mf  # noqa: E402

CONST_RE = re.compile(r"#(-?0x[0-9a-fA-F]+|\d+)")
WORD_RE = re.compile(r"[A-Za-z_]\w*")


def raw_lines(name: str) -> tuple[list[str], list[str]]:
    size = mf.reference_size(name)
    rows = disasm(retail_bytes(name, size), addr_from_name(name))
    return [t for _, _, t in rows], [fs._shape(t) for _, _, t in rows]


def sibling_rank(name: str, n: int) -> list[tuple[float, float, str, str, str]]:
    t_raw, t_shape = raw_lines(name)
    funcs = json.loads(fs.MATCHED.read_text())["functions"]
    cache = fs._load_cache()
    dirty = False
    out = []
    tsize = mf.reference_size(name)
    lo, hi = tsize * 0.5, tsize * 1.5
    for f in funcs:
        if f.get("kind") != "semantic" or f["name"] == name:
            continue
        other = f["name"]
        ent = cache.get(other)
        if ent is None:
            try:
                size, shapes, mnems = fs._streams(other)
            except (FileNotFoundError, ValueError, OSError):
                continue
            ent = cache[other] = {"size": size, "shape": shapes, "mn": mnems}
            dirty = True
        if not (lo <= ent["size"] <= hi):
            continue
        shape_r = difflib.SequenceMatcher(None, t_shape, ent["shape"], autojunk=False).ratio()
        if shape_r < 0.80:
            continue
        out.append((shape_r, ent["size"], other, f.get("src", ""), f.get("symbol") or ""))
    if dirty:
        fs.CACHE.parent.mkdir(parents=True, exist_ok=True)
        fs.CACHE.write_text(json.dumps(cache))
    out.sort(reverse=True)
    return out[:n]


def align(name: str, other: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return (differing line pairs, differing constant pairs)."""
    a_raw, a_shape = raw_lines(other)   # sibling = "got"
    b_raw, b_shape = raw_lines(name)    # target = "want"
    pairs: list[tuple[str, str]] = []
    consts: list[tuple[str, str]] = []
    sm = difflib.SequenceMatcher(None, a_shape, b_shape, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        for k in range(max(i2 - i1, j2 - j1)):
            ai = i1 + k if i1 + k < i2 else i2 - 1
            bj = j1 + k if j1 + k < j2 else j2 - 1
            pairs.append((a_raw[ai], b_raw[bj]))
            ca = CONST_RE.findall(a_raw[ai])
            cb = CONST_RE.findall(b_raw[bj])
            for x, y in zip(ca, cb):
                if x != y:
                    consts.append((x, y))
    # unique, preserving order
    seen = set()
    uniq = []
    for x, y in consts:
        if (x, y) in seen:
            continue
        seen.add((x, y))
        uniq.append((x, y))
    return pairs, uniq


def sub_literal(text: str, old: str, new: str) -> str:
    if old.startswith("0x") or new.startswith("0x"):
        pat = re.compile(r"(?<![0-9A-Za-z_])" + re.escape(old) + r"(?![0-9A-Za-z_])")
    else:
        pat = re.compile(r"(?<![0-9A-Za-z_])" + re.escape(old) + r"(?![0-9A-Za-z_])")
    return pat.sub(new, text)


def scan(min_shape: float) -> int:
    """Rank every remaining function by its closest matched sibling.

    The top rows are pure ports: dispatch these first, one worker each, and pass
    the printed sibling plus `PORT.md` instead of asking for a from-scratch
    recovery.  Writes `docs/decomp-ports.md` so the lane list survives `make clean`.
    """
    import progress  # local: progress pulls in the manifest machinery

    rows = []
    remaining = progress._remaining_unmatched()
    for i, (name, score, status, size) in enumerate(remaining, 1):
        try:
            ranked = sibling_rank(name, 1)
        except (FileNotFoundError, ValueError, OSError):
            continue
        if not ranked:
            continue
        shape, ssize, other, src, sym = ranked[0]
        rows.append((shape, size, name, score, status, other, src))
        print(f"[{i:>3}/{len(remaining)}] {shape:.3f} {name} <- {other}", flush=True)
    rows.sort(key=lambda r: (-r[0], r[1]))

    strong = [r for r in rows if r[0] >= min_shape]
    print(f"\n{len(strong)} of {len(remaining)} remaining have a sibling >= {min_shape:.2f}")
    print(f"{'shape':>6} {'size':>5}  function        score        sibling")
    for shape, size, name, score, status, other, src in strong:
        print(f"{shape:6.3f} {size:5d}  {name:15s} {score:11s}  {other}")

    doc = ROOT / "docs" / "decomp-ports.md"
    lines = [
        "# Port lanes: remaining functions with a close matched sibling",
        "",
        "Generated by `port_siblings.py --scan`. A high shape ratio means the",
        "matched function's source is a starting point, not a from-scratch job:",
        "scaffold one with `port_siblings.py <fn> --write build/port/<fn>`.",
        "",
        "| shape | bytes | function | current score | closest sibling |",
        "|---|---|---|---|---|",
    ]
    for shape, size, name, score, status, other, src in rows:
        lines.append(f"| {shape:.3f} | {size} | `{name}` | {score} | `{other}` |")
    lines.append("")
    doc.write_text("\n".join(lines))
    print(f"\nwrote {doc.relative_to(ROOT)} ({len(rows)} rows)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("function", nargs="?")
    ap.add_argument("-n", type=int, default=5)
    ap.add_argument("--write", metavar="DIR", help="write PORT.md and best.c scaffold here")
    ap.add_argument("--min-shape", type=float, default=0.90)
    ap.add_argument("--score", action="store_true", help="score the scaffold with match_function")
    ap.add_argument("--scan", action="store_true",
                    help="rank every remaining function by its closest matched sibling")
    ap.add_argument("--scan-min", type=float, default=0.85,
                    help="only list scan rows at or above this shape (default 0.85)")
    args = ap.parse_args()

    if args.scan:
        return scan(args.scan_min)
    if not args.function:
        ap.error("name a function, or pass --scan")

    ranked = sibling_rank(args.function, args.n)
    print(f"{args.function}: {mf.reference_size(args.function)} bytes")
    if not ranked:
        print("no sibling above 0.80 shape similarity")
        return 0
    print(f"{'shape':>6} {'size':>5}  function        source")
    for shape, size, other, src, sym in ranked:
        print(f"{shape:6.3f} {size:5d}  {other:15s} {src}")

    strong = [r for r in ranked if r[0] >= args.min_shape]
    if not strong:
        print(f"\nno sibling at or above shape {args.min_shape:.2f}; closest is above")
        return 0

    shape, size, other, src, sym = strong[0]
    pairs, consts = align(args.function, other)
    print(f"\nclosest: {other} ({src})  shape {shape:.3f}  {len(pairs)} differing insns")
    print("\ndiffering instructions (sibling -> target):")
    for old, new in pairs[:24]:
        print(f"  {old:<42} | {new}")
    if len(pairs) > 24:
        print(f"  ... {len(pairs) - 24} more")
    if consts:
        print("\nconstants to change (sibling -> target):")
        for old, new in consts:
            print(f"  {old} -> {new}")

    if not args.write:
        print("\nadd --write DIR to scaffold best.c and PORT.md")
        return 0

    out = ROOT / args.write
    out.mkdir(parents=True, exist_ok=True)
    src_path = ROOT / src
    text = src_path.read_text()

    # Rename the matched function to the target symbol.
    names = set()
    if sym:
        names.add(sym)
    names.add(src_path.stem)
    for nm in names:
        if nm and nm != args.function:
            text = re.sub(r"\b" + re.escape(nm) + r"\b", args.function, text)
    for old, new in consts[:8]:
        text = sub_literal(text, old, new)
    (out / "best.c").write_text(text)

    lines = [
        f"# Port packet: {args.function}",
        "",
        f"- matched sibling: `{other}` (`{src}`), shape **{shape:.3f}**",
        f"- differing instructions: **{len(pairs)}**",
        f"- constants changed in the scaffold: {', '.join(f'{o}->{n}' for o, n in consts) or 'none'}",
        "",
        "`best.c` was scaffolded by renaming the sibling and substituting the",
        "differing immediates. It is a heuristic starting point — score it first:",
        "",
        "```bash",
        f"python3 tools/decomp/match_function.py {args.function} {args.write}/best.c --insn",
        "```",
        "",
        "## Differing instructions (sibling -> target)",
        "",
        "| sibling | target |",
        "|---|---|",
    ]
    for old, new in pairs:
        lines.append(f"| `{old}` | `{new}` |")
    (out / "PORT.md").write_text("\n".join(lines) + "\n")
    print(f"\nwrote {out/'best.c'} and {out/'PORT.md'}")

    if args.score:
        out_s = subprocess.run(
            [sys.executable, str(HERE / "match_function.py"), args.function,
             str(out / "best.c"), "--insn"],
            cwd=str(ROOT), capture_output=True, text=True,
        ).stdout.strip().splitlines()
        print("\n".join(out_s[-3:]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
