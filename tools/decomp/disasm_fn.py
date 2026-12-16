#!/usr/bin/env python3
"""Full disassembly of one remaining function, with pool and call annotations.

The 269 functions left in Phase 3b are opcode stubs: `src/matched/<fn>.c` is a
bare `.byte` blob and `asm/matchings/<fn>.s` is the matching byte dump, so there
is no readable Thumb listing in the tree. `agent_packet.py` shows an excerpt;
this prints the whole thing, which is what a 1–5 KB switch/table function needs.

  python3 tools/decomp/disasm_fn.py sub_08015E78            # full
  python3 tools/decomp/disasm_fn.py sub_08015E78 -n 60     # first 60 insns
  python3 tools/decomp/disasm_fn.py sub_08015E78 --from 0x200

Annotations:
  ldr rX, [pc, #N]  ->  `= 0x........` value of the literal pool word
  bl/b  targets      ->  `-> sub_080XXXXX` when it lands on a known symbol
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from asm_bytes import recorded_stub_bytes  # noqa: E402
from insn_diff import disasm  # noqa: E402

_PC_REL = re.compile(r"\[pc, #(\d+)\]")
_TARGET = re.compile(r"\b(?:bl|b|bne|beq|bcs|bcc|bhi|bls|bge|blt|bgt|ble|bmi|bpl|bvs|bvc)\b.*?([0-9a-f]{4,8})\b")


def known_symbol(addr: int) -> str | None:
    """Map a code address to the peel symbol that starts there, if any."""
    name = f"sub_{addr:08X}"
    for base in (ROOT / "asm" / "matchings", ROOT / "asm" / "nonmatchings"):
        if (base / f"{name}.s").is_file():
            return name
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("function")
    ap.add_argument("-n", "--count", type=int, default=0, help="max instructions")
    ap.add_argument("--from", dest="start", default="0", help="start offset (hex ok)")
    args = ap.parse_args()

    data = recorded_stub_bytes(args.function)
    if not data:
        print(f"no recorded bytes for {args.function}", file=sys.stderr)
        return 1
    base = int(args.function.split("_")[1], 16)
    start = int(str(args.start), 0)
    rows = disasm(data, base)
    shown = 0
    for off, raw_hex, text in rows:
        if off < start:
            continue
        if args.count and shown >= args.count:
            break
        note = ""
        m = _PC_REL.search(text)
        if m:
            pool = (off + 4 + int(m.group(1))) & ~3
            if pool + 4 <= len(data):
                word = int.from_bytes(data[pool : pool + 4], "little")
                note = f"  ; = 0x{word:08X}"
                sym = known_symbol(word) if 0x08000000 <= word < 0x0A000000 else None
                if sym:
                    note += f" {sym}"
        else:
            m = _TARGET.search(text)
            if m:
                addr = int(m.group(1), 16)
                if addr < 0x10000:  # branch target printed relative to the function
                    addr = base + addr
                sym = known_symbol(addr) if addr >= base else None
                if sym:
                    note = f"  ; -> {sym}"
        print(f"{off:04x}: {raw_hex:<10} {text}{note}")
        shown += 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
