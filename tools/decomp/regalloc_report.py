#!/usr/bin/env python3
"""Explain agbcc's global register allocation for a candidate C file.

This is the "Opus step" packaged as one command: it compiles the candidate the way
match_function.py does (same compiler selection and match-flags), adds the -dl/-dg
dumps, and prints every globally allocated pseudo in allocation ORDER with its
priority, the hard register it got, and the C source lines that use it.

    python3 tools/decomp/regalloc_report.py sub_080D4F88 src/decompiled/sub_080D4F88.c

How to use the output (see docs/lessons/haiku-opus-recipe.md):
  * Find the pseudos for the C values that sit in the wrong register in the
    `match_function.py --insn` diff (match them by the source lines shown).
  * Allocation goes top to bottom: higher `pri` picks first and takes the best
    free register. Equal `pri` -> the LOWER pseudo number goes first.
  * pri = floor(log2(refs)) * refs / live_length.  To move a value UP the list:
    more refs (use it more, nest a use in do{}while(0)), shorter live range
    (assign it later / use it sooner).  To move it DOWN: fewer refs (fewer sets,
    drop a temp that adds a set), longer live range (assign earlier).
  * A user var that loop.c replaces (pointer `next = dst + K`) can tie with a
    loop temp; deleting the named local lets loop.c create the pseudo itself,
    which changes the pseudo number and so the tie-break.
"""
from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

import match_function as mf  # noqa: E402

_NOTE_LINE = re.compile(r'^\(note \d+ \d+ \d+ \("([^"]*)"\) (\d+)\)')
_INSN_START = re.compile(r"^\((insn|jump_insn|call_insn) \d+")
_REG = re.compile(r"\(reg(?:/[a-z/]+)?:[A-Z]+ (\d+)")


def run_dumps(c_path: Path, workdir: Path) -> Path:
    i_path = workdir / "x.i"
    mf.preprocess(c_path, i_path, quiet=True)
    compiler = mf.match_compiler(c_path)
    flags = mf.extra_cflags(c_path)
    subprocess.run(
        [str(compiler), "x.i", "-o", "x.s", "-mthumb-interwork", "-O2", "-g",
         "-fhex-asm", *flags, "-dl", "-dg"],
        check=True, cwd=str(workdir), capture_output=True, text=True,
    )
    return workdir


def pseudo_lines(greg: str) -> dict[int, list[int]]:
    """pseudo number -> source line numbers (in order of first use)."""
    uses: dict[int, list[int]] = defaultdict(list)
    line = 0
    in_insn = False
    for raw in greg.splitlines():
        m = _NOTE_LINE.match(raw)
        if m:
            line = int(m.group(2))
            continue
        if _INSN_START.match(raw):
            in_insn = True
        if raw.startswith("(note") or raw.startswith("(code_label") or raw.startswith("(barrier"):
            in_insn = False
        if in_insn and line:
            for r in _REG.findall(raw):
                n = int(r)
                if line not in uses[n]:
                    uses[n].append(line)
    return uses


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("function")
    ap.add_argument("c_file")
    ap.add_argument("--lines", type=int, default=3, help="source lines to show per pseudo")
    ap.add_argument("--keep", help="directory to keep the dumps in")
    args = ap.parse_args()

    c_path = Path(args.c_file).resolve()
    src = c_path.read_text().splitlines()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(args.keep) if args.keep else Path(tmp)
        work.mkdir(parents=True, exist_ok=True)
        try:
            run_dumps(c_path, work)
        except subprocess.CalledProcessError as e:
            print(e.stderr or e.stdout, file=sys.stderr)
            return 2
        greg = (work / "x.i.greg").read_text()
        lreg = (work / "x.i.lreg").read_text()

    m = re.search(r";; \d+ regs to allocate: ([\d ]+)", greg)
    if not m:
        print("no global allocation in this function (all pseudos local)")
        return 0
    alloc = [int(x) for x in m.group(1).split()]
    disp = {int(a): int(b) for a, b in re.findall(
        r"(\d+) in (\d+)", greg.split("Register dispositions:")[1].split(";; Hard")[0])}
    rows = {int(a): (int(b), int(c)) for a, b, c in re.findall(
        r"Register (\d+), refs = (\d+), live_length = (-?\d+)", greg)}
    info = {int(a): b for a, b in re.findall(r"^Register (\d+) used (.*)$", lreg, re.M)}
    uses = pseudo_lines(lreg)  # greg insns already show hard regs

    print(f"{c_path.name}: global allocation order ({mf.match_compiler(c_path).name})")
    print("order pseudo  refs  len   pri    reg   kind        source")
    for k, r in enumerate(alloc, 1):
        n, ln = rows.get(r, (0, 0))
        pri = int((int(math.log2(n)) if n > 0 else 0) * n / ln * 10000) if ln > 0 else 0
        hard = disp.get(r)
        reg = "spill" if hard is None or hard < 0 else f"r{hard}"
        meta = info.get(r, "")
        kind = "user var" if "user var" in meta else ("pointer" if "pointer" in meta else "temp")
        sets = re.search(r"set (\d+) time", meta)
        if sets:
            kind += f" s{sets.group(1)}"
        lines = uses.get(r, [])[: args.lines]
        text = " | ".join(f"L{l}: {src[l - 1].strip()[:40]}" for l in lines if 0 < l <= len(src))
        print(f"{k:>5} {r:>6} {n:>5} {ln:>4} {pri:>6}  {reg:>5}  {kind:<11} {text}")
    print("\nHigher pri allocates first; equal pri -> lower pseudo first. "
          "pri = floor(log2(refs))*refs/len*10000.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
