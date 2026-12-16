#!/usr/bin/env python3
"""Add targeted decomp-permuter macros to a close seed.

The permuter's pure random search is weak on agbcc near-misses. This wraps the body
in PERM_RANDOMIZE and adds a few *targeted* multi-choice macros for the levers that
actually move codegen: commutative operand order in conditions, and declaration order.

    python3 tools/decomp/perm_seed.py src/decompiled/sub_0804B978.c
    python3 tools/decomp/perm_seed.py <seed> -o build/perm/sub_0804B978.c --max-swaps 6

Then:
    python3 tools/decomp/permuter/auto.py <fn> --seed build/perm/<fn>.c --seconds 600
(see auto.py --help for the seed flag; otherwise import the file into nonmatchings/).

The output is a normal C file; macros are only understood by the permuter, so never
integrate the generated file directly.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

FUNC_OPEN = re.compile(r"^[A-Za-z_][\w \t\*]*\b\w+\s*\([^;{}]*\)\s*\{", re.M)
DECL = re.compile(r"^([ \t]*)(u8|s8|u16|s16|u32|s32)\s+(\w+)(\[[^\]]*\])?;\s*$", re.M)
COND = re.compile(r"([A-Za-z0-9_\.\->\[\]]+)\s*(==|!=|&|\||\^)\s*([A-Za-z0-9_\.\->\[\]]+)")


def find_body(text: str):
    m = FUNC_OPEN.search(text)
    if not m:
        return None
    open_i = text.index("{", m.start())
    depth = 0
    for i in range(open_i, len(text)):
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return open_i, i
    return None


def swap_commutatives(body: str, limit: int) -> tuple[str, int]:
    out = []
    pos = 0
    n = 0
    for m in COND.finditer(body):
        if n >= limit:
            break
        a, op, b = m.group(1), m.group(2), m.group(3)
        if a == b:
            continue
        out.append(body[pos:m.start()])
        out.append(f"PERM_GENERAL({a} {op} {b}, {b} {op} {a})")
        pos = m.end()
        n += 1
    out.append(body[pos:])
    return "".join(out), n


def swap_decls(text: str) -> tuple[str, int]:
    decls = list(DECL.finditer(text))
    # only simple one-variable declarations inside the function
    simple = [d for d in decls if not d.group(4)]
    if len(simple) < 2:
        return text, 0
    a, b = simple[-2], simple[-1]
    if text[a.end():b.start()].strip():
        return text, 0
    d1 = a.group(2) + " " + a.group(3) + ";"
    d2 = b.group(2) + " " + b.group(3) + ";"
    repl = f"{a.group(1)}PERM_GENERAL({d1} {d2}, {d2} {d1})"
    return text[:a.start()] + repl + text[b.end():], 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("seed")
    ap.add_argument("-o", "--out")
    ap.add_argument("--max-swaps", type=int, default=6)
    ap.add_argument("--no-decl", action="store_true")
    a = ap.parse_args()

    path = Path(a.seed)
    text = path.read_text()
    span = find_body(text)
    if not span:
        raise SystemExit("could not find a function body")
    o, c = span
    body = text[o + 1:c]
    body, n_swap = swap_commutatives(body, a.max_swaps)
    text = text[:o + 1] + body + text[c:]

    if not a.no_decl:
        text, n_decl = swap_decls(text)
    else:
        n_decl = 0

    span = find_body(text)
    o, c = span
    body = text[o + 1:c]
    if "PERM_RANDOMIZE" not in body:
        text = text[:o + 1] + "\nPERM_RANDOMIZE(\n" + body + "\n)\n" + text[c:]

    out = Path(a.out) if a.out else path.with_suffix(".perm.c")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(f"wrote {out}  (swap={n_swap}, decl={n_decl}, randomize=on)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
