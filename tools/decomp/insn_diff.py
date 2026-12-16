#!/usr/bin/env python3
"""Instruction-level diff of compiled vs retail Thumb code.

Byte scores hide *where* a function differs; this disassembles both byte strings
with objdump (same base address, so branch targets line up) and diffs them line
by line, with branch targets shown as function-relative offsets.

Library use (match_function.py --insn, find_siblings.py):
    lines = disasm(data, addr)          # [(offset, raw_hex, text)]
    print(format_insn_diff(got, want, addr))
    n = insn_diff_count(got, want, addr)

CLI:
    python3 tools/decomp/insn_diff.py sub_080E3574 path/to/candidate.c [--context 3]
"""
from __future__ import annotations

import argparse
import difflib
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_LINE = re.compile(r"^\s*([0-9a-f]+):\s+([0-9a-f ]+?)\s{2,}(.*)$")
_ABS = re.compile(r"\b0x([0-9a-f]{7,8})\b")


def disasm(data: bytes, addr: int) -> list[tuple[int, str, str]]:
    """Disassemble raw Thumb bytes based at `addr` -> [(offset, hex, text)]."""
    if not data:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "fn.bin"
        path.write_bytes(data)
        out = subprocess.run(
            [
                "arm-none-eabi-objdump", "-D", "-b", "binary", "-m", "arm",
                "-M", "force-thumb", f"--adjust-vma={addr:#x}", str(path),
            ],
            check=True, capture_output=True, text=True,
        ).stdout
    rows: list[tuple[int, str, str]] = []
    end = addr + len(data)
    for line in out.splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        pc = int(m.group(1), 16)
        text = m.group(3).split(";")[0].strip()
        text = re.sub(r"\s+", " ", text)

        def rel(mm: re.Match[str]) -> str:
            target = int(mm.group(1), 16)
            if addr <= target < end:
                return f"<+{target - addr:#x}>"
            return mm.group(0)

        text = _ABS.sub(rel, text)
        rows.append((pc - addr, m.group(2).replace(" ", ""), text))
    return rows


def _texts(rows: list[tuple[int, str, str]]) -> list[str]:
    return [t for _, _, t in rows]


def insn_diff_count(got: bytes, want: bytes, addr: int) -> int:
    """Number of instruction lines that differ (inserted, deleted or replaced)."""
    a, b = _texts(disasm(want, addr)), _texts(disasm(got, addr))
    n = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            n += max(i2 - i1, j2 - j1)
    return n


def format_insn_diff(got: bytes, want: bytes, addr: int, context: int = 3) -> str:
    """Side-by-side diff of differing regions: retail | compiled."""
    wr, gr = disasm(want, addr), disasm(got, addr)
    a, b = _texts(wr), _texts(gr)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    out = [f"{'retail':<44}| compiled"]
    total = 0
    for group in sm.get_grouped_opcodes(context):
        out.append("-" * 80)
        for tag, i1, i2, j1, j2 in group:
            if tag != "equal":
                total += max(i2 - i1, j2 - j1)
            span = max(i2 - i1, j2 - j1)
            for k in range(span):
                left = f"{wr[i1 + k][0]:#06x} {a[i1 + k]}" if i1 + k < i2 else ""
                right = f"{gr[j1 + k][0]:#06x} {b[j1 + k]}" if j1 + k < j2 else ""
                mark = " " if tag == "equal" else "*"
                out.append(f"{mark}{left:<43}| {right}")
    out.insert(0, f"instruction diffs: {total} (retail {len(a)} insns, compiled {len(b)})")
    return "\n".join(out)


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import match_function as mf  # noqa: E402
    from asm_bytes import addr_from_name  # noqa: E402

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("function")
    ap.add_argument("c_file")
    ap.add_argument("--context", type=int, default=3)
    args = ap.parse_args()
    got, want, info = mf.compile_and_score(args.function, Path(args.c_file))
    print(mf.format_score(info))
    if got == want:
        print("MATCH")
        return 0
    print(format_insn_diff(got, want, addr_from_name(args.function), args.context))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
