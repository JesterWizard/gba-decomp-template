#!/usr/bin/env python3
"""Register-allocation priority report for one candidate C file.

Compiles a scratch .c the same way match_function.py does, but with the
agbcc `-dflg` dump enabled, then ranks the pseudo-registers from the
`x.i.lreg` dump by allocator priority:

    priority = floor(log2(refs)) * refs / live_insns

The allocator hands out registers in descending priority, so the entry
that loses its register is usually the one whose live range is too short
or whose ref count is too low. Use this to see *why* a variant lands in
the wrong register instead of sweeping blind.

usage:
    python3 tools/decomp/alloc_report.py <function> <candidate.c> [--top 12]
    python3 tools/decomp/alloc_report.py sub_08045570 scratch.c --compiler agbcc

Output lines: reg  refs  insns  priority  flags   (flags = 'pointer' /
'crosses call'). Dump files go under build/alloc/<function>/.
"""
from __future__ import annotations

import argparse
import math
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "decomp"))

import match_function as mf  # noqa: E402  (CPPFLAGS, COMPILERS, match_compiler)

LREG_RE = re.compile(r"^Register (\d+) used (\d+) times across (\d+) insns;(.*)$", re.M)


def run_dump(function: str, c_path: Path, compiler_name: str) -> dict[int, tuple[int, int, str]]:
    out_dir = ROOT / "build" / "alloc" / function
    out_dir.mkdir(parents=True, exist_ok=True)
    pre = out_dir / "x.i"
    cpp = ["arm-none-eabi-gcc", "-E", *mf.CPPFLAGS, str(c_path), "-o", str(pre)]
    subprocess.run(cpp, check=True, capture_output=True, text=True)
    for stale in out_dir.glob("x.i.*"):
        stale.unlink()
    comp = mf.COMPILERS[compiler_name]
    subprocess.run(
        [str(comp), str(pre), "-o", str(out_dir / "x.s"), "-mthumb-interwork",
         "-O2", "-fhex-asm", "-dflg"],
        check=True, capture_output=True, text=True, cwd=out_dir,
    )
    dump = out_dir / "x.i.lreg"
    if not dump.exists():
        raise SystemExit(f"no lreg dump written to {dump}")
    regs: dict[int, tuple[int, int, str]] = {}
    for m in LREG_RE.finditer(dump.read_text()):
        regs[int(m[1])] = (int(m[2]), int(m[3]), m[4].strip())
    return regs


def rank(regs: dict[int, tuple[int, int, str]]) -> list[tuple[int, int, int, float, str]]:
    rows = []
    for reg, (refs, insns, extra) in regs.items():
        if refs <= 0 or insns <= 0:
            continue
        prio = math.floor(math.log2(refs)) * refs / insns
        flags = []
        if "pointer" in extra:
            flags.append("pointer")
        if "crosses" in extra and "call" in extra:
            flags.append("crosses call")
        rows.append((prio, reg, refs, insns, ", ".join(flags)))
    rows.sort(reverse=True)
    return [(reg, refs, insns, round(prio, 4), flags) for prio, reg, refs, insns, flags in rows]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("function")
    ap.add_argument("c_file", type=Path)
    ap.add_argument("--compiler", default=None,
                    help="agbcc or old_agbcc (default: the file's match-compiler line)")
    ap.add_argument("--top", type=int, default=12)
    args = ap.parse_args()

    c_path = args.c_file.resolve()
    if args.compiler:
        name = args.compiler
    else:
        name = mf.match_compiler(c_path).stem  # 'agbcc' or 'old_agbcc'
    regs = run_dump(args.function, c_path, name)
    rows = rank(regs)
    print(f"{args.function}  compiler={name}  registers={len(regs)}")
    print(f"{'reg':>5} {'refs':>5} {'insns':>6} {'prio':>8}  flags")
    for reg, refs, insns, prio, flags in rows[: args.top]:
        print(f"{reg:>5} {refs:>5} {insns:>6} {prio:>8}  {flags}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
