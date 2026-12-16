#!/usr/bin/env python3
"""List the functions still hidden in unmatched ROM gaps.

`analysis/functions.json` only tracks the functions Luvdis found at day zero.
The ROM gaps (`asm/rom_gap_*.s`, still `.incbin`'d from the baserom) hold
more code. This finds its function entry points:

* every 4-byte-aligned `bl` target that lands in a gap, from matched code or
  from the gap functions found by the prologue scan;
* every `push {..., lr}` prologue in a gap that follows a return (or the gap
  start / alignment padding) and runs into a return of its own.

Functions that save no registers and are reached only through pointer tables
are missed, so the list is a lower bound. Sizes run to the next entry point or
the gap end, so they can include trailing jump tables or data.

  python3 tools/decomp/gap_functions.py            # summary
  python3 tools/decomp/gap_functions.py --readme   # rewrite README's section
  python3 tools/decomp/gap_functions.py --seeds    # add them to function_seeds.cfg

After `--seeds`, `python3 tools/decomp/generate_asm.py --force` has Luvdis
disassemble them into asm/nonmatchings/ with exact sizes, which registers
them as functions for every other tool.
"""
from __future__ import annotations

import argparse
import bisect
import json
import re
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "decomp"))

import groups  # noqa: E402

ROM_BASE = 0x08000000
CODE_END = 0x080F23D0  # libgcc and data follow
import os
LIB_END = int(os.environ.get("GBA_LIB_END", "0x080F270C"), 0)  # end of libgcc.a + libc.a memcpy (per-game; measured at project init)
# ARM-mode functions (address -> size); the Thumb tracer skips them.
#   0x080000C0: crt0 reset entry (sets the IRQ/system stacks, installs the
#               IRQ handler at 0x03007FFC, enters the Thumb main loop 0x080E1B9C).
#   0x080000FC: crt0 IRQ dispatcher (the handler installed above).
#   0x080F1D78: 0x120-word routine sub_080EEDC4 DMA-copies to RAM and runs there.
ARM_FUNCS = {0x080000C0: 0x3C, 0x080000FC: 0x134, 0x080F1D78: 0x480}
CRT0_END = 0x08000230  # header + crt0 stay in asm/rom.s
README = ROOT / "README.md"
SECTION = "## Remaining functions to match"
SEEDS = ROOT / "analysis" / "function_seeds.cfg"
SEED_HDR = "# Gap function entry points (tools/decomp/gap_functions.py --seeds)."
_GAP_HDR = re.compile(r"Unmatched ROM 0x([0-9A-Fa-f]+)\.\.0x([0-9A-Fa-f]+)")
_RETS = {0x4770, 0x4700, 0x4708, 0x4710, 0x4718, 0x4720, 0x4728, 0x4730, 0x4738}


def is_ret(h: int) -> bool:
    return (h & 0xFF00) == 0xBD00 or h in _RETS


def _valid(h: int) -> bool:
    """False for halfwords agbcc never emits on the ARM7TDMI (Thumb-1)."""
    if h == 0xFFFF or (h & 0xFF00) in (0xDE00, 0xB100, 0xB200, 0xB300, 0xB600, 0xB800, 0xB900,
                                       0xBA00, 0xBB00, 0xBE00, 0xBF00):
        return False
    if (h & 0xF800) == 0xE800:  # blx suffix (ARMv5)
        return False
    if (h & 0xFF80) == 0x4780:  # blx reg (ARMv5)
        return False
    if (h & 0xFC00) == 0x4400 and (h & 0x0300) != 0x0300 and not (h & 0xC0):
        return False  # hi-register op on two low registers: unpredictable
    return True


def make_tracer(rom: bytes):
    """trace(entry, lo, hi) -> (ok, calls, literals, pools, code) over the ROM.

    Follows every path from entry within [lo, hi) as agbcc Thumb code: `bl`
    calls (and agbcc's in-function far jumps), conditional and unconditional
    branches, `mov pc` jump tables, literal-pool loads. ok is False when a path
    leaves the range, decodes as something agbcc never emits, or runs into a
    literal pool.
    """
    end_rom = ROM_BASE + len(rom)

    def hw(a: int) -> int:
        return struct.unpack_from("<H", rom, a - ROM_BASE)[0]

    def wd(a: int) -> int:
        return struct.unpack_from("<I", rom, a - ROM_BASE)[0]

    def trace(entry: int, lo: int, hi: int):
        """(ok, calls, literals, pools, code): follow every path from entry within [lo, hi)."""
        calls: set[int] = set()
        lits: set[int] = set()
        pools: set[int] = set()
        seen: set[int] = set()
        work = [entry]
        while work:
            a = work.pop()
            while True:
                if a in seen:
                    break
                if not (lo <= a < hi) or a in pools:
                    return False, calls, lits, pools, seen
                seen.add(a)
                h = hw(a)
                if not _valid(h):
                    return False, calls, lits, pools, seen
                if (h & 0xF800) == 0xF000:
                    if a + 4 > hi or (hw(a + 2) & 0xF800) != 0xF800:
                        return False, calls, lits, pools, seen
                    off = ((h & 0x7FF) << 12) | ((hw(a + 2) & 0x7FF) << 1)
                    if off & 0x400000:
                        off -= 0x800000
                    t = a + 4 + off
                    if not (ROM_BASE <= t < LIB_END):
                        return False, calls, lits, pools, seen
                    if lo < t < hi:  # agbcc's far jump inside a huge function
                        a = t
                        continue
                    calls.add(t)
                    a += 4
                    continue
                if (h & 0xF800) == 0xF800:
                    return False, calls, lits, pools, seen
                if (h & 0xF800) == 0x4800:
                    t = ((a + 4) & ~3) + (h & 0xFF) * 4
                    if t + 4 <= end_rom:
                        pools.add(t)
                        pools.add(t + 2)
                        w = wd(t)
                        if w & 1 and ROM_BASE <= w - 1 < CODE_END:
                            lits.add(w - 1)
                    a += 2
                    continue
                if (h & 0xF000) == 0xD000:  # conditional branch (0xDExx/0xDFxx handled)
                    if (h & 0x0F00) == 0x0F00:  # swi
                        if h == 0xDF00:  # SoftReset does not return
                            break
                        a += 2
                        continue
                    off = h & 0xFF
                    off = off - 256 if off & 0x80 else off
                    work.append(a + 4 + off * 2)
                    a += 2
                    continue
                if (h & 0xF800) == 0xE000:
                    off = h & 0x7FF
                    off = off - 2048 if off & 0x400 else off
                    a = a + 4 + off * 2
                    continue
                if is_ret(h):
                    break
                if (h & 0xFF87) == 0x4687:  # mov pc, rX: jump table follows
                    # the table address is the literal loaded just before
                    # (agbcc: ldr rT, =table; adds; ldr; mov pc), past any
                    # other literals that sit between `mov pc` and the table
                    t = (a + 2 + 3) & ~3
                    for b in range(a - 2, max(lo, a - 12) - 1, -2):
                        hb = hw(b)
                        if (hb & 0xF800) == 0x4800:
                            lit = wd(((b + 4) & ~3) + (hb & 0xFF) * 4)
                            if t <= lit < hi and lit - t <= 64:
                                pools.update(range(t, lit, 2))
                                t = lit
                                break
                    while t + 4 <= hi:
                        w = wd(t)
                        if lo <= w < hi and not w & 1:  # cases may sit before the switch
                            pools.update((t, t + 2))
                            work.append(w)
                            t += 4
                        else:
                            break
                    break
                if (h & 0xFF00) == 0xBD00 or (h & 0xFF87) == 0x4700:
                    break
                a += 2
        return True, calls, lits, pools, seen

    return trace


def traced_end(rom: bytes, entry: int, hi: int) -> int | None:
    """End of the code and literal pools reached from entry, below hi (None if untraceable)."""
    ok, _, _, pools, code = make_tracer(rom)(entry, entry, hi)
    if not ok or not code:
        return None
    end = max(code) + 2
    return max([end] + [p + 2 for p in pools if p < hi])


def find(rom: bytes) -> list[dict]:
    """Every function entry point in the unmatched ROM gaps, to a fixed point.

    Entry candidates are `bl` targets and function-pointer literals (`ldr rX, =f+1`)
    in traced code, odd pointers in pointer tables anywhere in the ROM, and
    `push {..., lr}` prologues after a return. A candidate counts only if it is
    4-byte aligned (agbcc aligns every function), starts its gap or follows a
    return or padding, and a control-flow trace from it stays inside the gap,
    decodes as Thumb-1 and ends every path in a return. Newly accepted
    functions are traced for more candidates until nothing changes.
    """
    end_rom = ROM_BASE + len(rom)

    def hw(a: int) -> int:
        return struct.unpack_from("<H", rom, a - ROM_BASE)[0]

    def wd(a: int) -> int:
        return struct.unpack_from("<I", rom, a - ROM_BASE)[0]

    gaps = []
    for path in sorted((ROOT / "asm").glob("rom_gap_*.s")):
        m = _GAP_HDR.search(path.read_text()[:200])
        if m:
            start, end = int(m.group(1), 16), int(m.group(2), 16) + 1
            if start < CODE_END:
                gaps.append((start, min(end, CODE_END)))
    gaps.sort()
    gap_starts = [g[0] for g in gaps]

    def gap_of(a: int) -> tuple[int, int] | None:
        i = bisect.bisect_right(gap_starts, a) - 1
        return gaps[i] if i >= 0 and gaps[i][0] <= a < gaps[i][1] else None

    trace = make_tracer(rom)

    funcs = json.loads((ROOT / "analysis" / "functions.json").read_text())["functions"]
    spans = sorted((int(f["addr"], 16), int(f.get("size") or 0)) for f in funcs)

    calls: set[int] = set()
    lits: set[int] = set()
    pools: set[int] = set()
    registered_code: set[int] = set()
    for s, n in spans:
        if n and s < CODE_END and s not in ARM_FUNCS:
            _, c, l, p, seen = trace(s, s, s + n)
            registered_code |= seen - {s}
            calls |= c
            lits |= l
            pools |= p

    # pointer tables: two or more consecutive Thumb function pointers
    def fptr(w: int) -> bool:
        return bool(w & 1) and ROM_BASE <= w - 1 < CODE_END and (w - 1) % 4 == 0

    tables: set[int] = set()
    for o in range(0, len(rom) - 7, 4):
        w = struct.unpack_from("<I", rom, o)[0]
        if fptr(w):
            prev = struct.unpack_from("<I", rom, o - 4)[0] if o >= 4 else 0
            nxt = struct.unpack_from("<I", rom, o + 4)[0]
            if fptr(prev) or fptr(nxt):
                tables.add(w - 1)

    def after_return(a: int, s: int) -> bool:
        if a == s or hw(a - 2) == 0:
            return True
        # the end of a literal pool: a return before it, every word between a pool word
        b = a - 2
        while b >= s and b in pools:
            b -= 2
        return b >= s and is_ret(hw(b)) or any(is_ret(hw(x)) for x in range(max(s, a - 4), a, 2))

    prologues: set[int] = set()
    for s, e in gaps:
        for a in range(s + (-s) % 4, e, 4):
            if (hw(a) & 0xFF00) == 0xB500:
                prologues.add(a)

    # agbcc emits functions back to back: whatever follows a function (past
    # alignment padding) is the next function, even one nothing calls (a dead
    # leaf such as `bx lr`). Seed the head of every gap and every new end.
    def head(a: int, e: int) -> int | None:
        a += (-a) % 4
        while a < e and hw(a) == 0 and a % 4 == 0 and hw(a + 2) == 0:
            a += 4
        return a if a < e else None

    heads = {h for s, e in gaps if (h := head(s, e)) is not None}

    reg_starts = sorted(x for x, _ in spans if x < CODE_END)
    matched = {int(f["addr"], 16) for f in funcs if f.get("status") == "matched"}
    swallowed: set[int] = set()
    starts: set[int] = set()
    rejected: set[int] = set()
    body: dict[int, set[int]] = {}  # entry -> addresses its trace decoded as code
    while True:
        inner = registered_code.union(*body.values())
        cand = (calls | lits | tables | prologues | heads) - starts - rejected - pools
        progress = False
        for a in sorted(cand):
            g = gap_of(a)
            if not g or a % 4 or a in inner or not after_return(a, g[0]):
                rejected.add(a)
                continue
            # a function runs up to the next known entry in its gap
            nxt = min([x for x in starts if a < x < g[1]] or [g[1]])
            ok, c, l, p, seen = trace(a, a, nxt)
            if not ok and nxt == g[1]:
                # the code may run on through registered entries that are not
                # functions (pool words seeded before this one was known)
                k = bisect.bisect_left(reg_starts, g[1])
                for j in range(k, min(k + 8, len(reg_starts))):
                    hi = reg_starts[j + 1] if j + 1 < len(reg_starts) else CODE_END
                    if reg_starts[j] in matched:
                        break
                    ok, c, l, p, seen = trace(a, a, hi)
                    if ok:
                        nxt = hi
                        swallowed.update(x for x in reg_starts[k : j + 1] if x < max(seen))
                        break
            if not ok or a in pools:
                rejected.add(a)
                continue
            starts.add(a)
            body[a] = seen
            end = max([max(seen) + 2] + [x + 2 for x in p if x < nxt])
            if (h := head(end, g[1])) is not None:
                heads.add(h)
            inner |= seen
            calls |= c
            lits |= l
            pools |= p
            progress = True
        # an entry that another function's trace runs through is a branch
        # target inside that function, not a function of its own
        inside = {a for a in starts if any(a in seen for b, seen in body.items() if b != a)}
        if inside:
            starts -= inside
            rejected |= inside
            for a in inside:
                body.pop(a)
            progress = True
        if not progress:
            break
    starts -= pools
    find.swallowed = swallowed  # registered entries inside a function found here
    ordered = sorted(starts)
    out = []
    for i, a in enumerate(ordered):
        g = gap_of(a)
        nxt = ordered[i + 1] if i + 1 < len(ordered) and ordered[i + 1] < g[1] else g[1]
        out.append(
            {
                "name": f"sub_{a:08X}",
                "addr": a,
                "size": nxt - a,
                "called": a in calls,
                "unit": groups.unit_for(f"sub_{a:08X}") or "",
            }
        )
    return out


def inside_registered(rom: bytes) -> list[int]:
    """Registered entry points that the previous function's code runs through.

    Such an "entry" is a case label or literal-pool word inside a bigger
    function (usually a switch whose jump table hid the rest of it), not a
    function of its own.
    """
    trace = make_tracer(rom)
    funcs = json.loads((ROOT / "analysis" / "functions.json").read_text())["functions"]
    starts = sorted({int(f["addr"], 16) for f in funcs if int(f["addr"], 16) < CODE_END})
    out = []
    for i in range(len(starts) - 1):
        a, b = starts[i], starts[i + 1]
        if a in out or a in ARM_FUNCS:
            continue
        ok, _, _, _, _ = trace(a, a, b)
        if ok:
            continue
        for k in range(i + 2, min(i + 10, len(starts) + 1)):
            hi = starts[k] if k < len(starts) else CODE_END
            ok, _, _, _, code = trace(a, a, hi)
            if ok:
                out += [x for x in starts[i + 1 : k] if x < max(code)]
                break
    return out


def check(rom: bytes) -> list[str]:
    """Prove the function list complete; return the problems found (none = complete).

    Every byte of the code region (ROM start .. end of libc's memcpy) must be
    the cartridge header, a registered function, libgcc/memcpy, or 2-byte
    alignment padding; every registered Thumb function must trace cleanly
    within its recorded size (so no entry point is a literal-pool word or a
    case label inside another function); and nothing left in a gap may look
    like a function entry point.
    """
    problems = []
    trace = make_tracer(rom)
    funcs = json.loads((ROOT / "analysis" / "functions.json").read_text())["functions"]
    spans = sorted((int(f["addr"], 16), int(f.get("size") or 0)) for f in funcs)
    covered = bytearray(LIB_END - ROM_BASE)
    covered[: 0xC0] = b"\1" * 0xC0  # cartridge header
    covered[CODE_END - ROM_BASE :] = b"\1" * (LIB_END - CODE_END)  # libgcc + memcpy
    starts = [a for a, _ in spans if a < CODE_END]
    pools: set[int] = set()
    for i, (a, n) in enumerate(spans):
        if a >= CODE_END:
            continue
        covered[a - ROM_BASE : a + n - ROM_BASE] = b"\1" * n
        if a in ARM_FUNCS:
            continue
        nxt = starts[i + 1] if i + 1 < len(starts) else CODE_END
        ok, _, _, p, code = trace(a, a, nxt)
        pools |= p
        if not ok:
            problems.append(f"sub_{a:08X}: code does not trace within the next function")
        elif max([max(code) + 2] + [x + 2 for x in p if x < nxt]) > a + n:
            problems.append(f"sub_{a:08X}: code runs past its recorded size {n}")
    problems += [f"sub_{a:08X}: entry point is a literal-pool word" for a in starts if a in pools]
    i = 0
    while i < len(covered):
        if covered[i]:
            i += 1
            continue
        j = i
        while j < len(covered) and not covered[j]:
            j += 1
        if not (j - i == 2 and rom[i : j] == b"\0\0" and (ROM_BASE + i) % 4 == 2):
            problems.append(f"0x{ROM_BASE + i:08X}..0x{ROM_BASE + j:08X}: {j - i} bytes in no function")
        i = j
    left = [f for f in find(rom) if f["addr"] not in {a for a, _ in spans}]
    problems += [f"{f['name']}: entry point not registered" for f in left]
    return problems


def registered_unmatched() -> list[dict]:
    """Every disassembled function that has no matching C yet, exact sizes."""
    libgcc = {"sub_080F240C", "sub_080F24A0", "sub_080F24A4", "sub_080F25EC"}
    rows = json.loads((ROOT / "analysis" / "functions.json").read_text())["functions"]
    out = []
    for r in rows:
        if r.get("status") == "matched" or r["name"] in libgcc:
            continue
        out.append(
            {
                "name": r["name"],
                "addr": int(r["addr"], 16),
                "size": int(r.get("size") or 0),
                "callers": len(r.get("callers") or []),
                "unit": groups.unit_for(r["name"]) or "",
            }
        )
    return sorted(out, key=lambda r: r["addr"])


def render(rows: list[dict]) -> str:
    total = sum(f["size"] for f in rows)
    lines = [
        SECTION,
        "",
        f"**{len(rows)} functions, {total:,} bytes** still have no matching C. Most of them",
        "lived in the unmatched ROM gaps (`asm/rom_gap_*.s`) and were not in the day-zero",
        "function list; `tools/decomp/gap_functions.py --seeds` found their entry points",
        "(`bl` targets, function-pointer literals and tables, `push {..., lr}` prologues",
        "and whatever directly follows a known function) and Luvdis disassembled them",
        "into `asm/nonmatchings/` with exact sizes. The list is complete:",
        "`make check-functions` proves every byte of the code region",
        "(0x08000000..LIB_END) is the header, a listed function, libgcc/memcpy, or",
        "2-byte alignment padding. `Unit` is the reconstructed source file",
        "(`src/<unit>.c`, see [`docs/translation-units.md`](docs/translation-units.md))",
        "each belongs in. Regenerate with `python3 tools/decomp/gap_functions.py --readme`",
        "after `make analyze`.",
        "",
        "<details>",
        f"<summary>All {len(rows)} remaining functions</summary>",
        "",
        "| Function | Size | Callers | Unit |",
        "|----------|-----:|--------:|------|",
    ]
    for f in rows:
        lines.append(f"| `{f['name']}` | {f['size']} | {f['callers'] or ''} | `{f['unit']}` |")
    lines += ["", "</details>", ""]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--readme", action="store_true", help="rewrite README's remaining-functions section")
    ap.add_argument("--json", action="store_true", help="print the list as JSON")
    ap.add_argument("--seeds", action="store_true", help="add the entry points to function_seeds.cfg")
    ap.add_argument("--check", action="store_true", help="prove the function list complete (exit 1 if not)")
    args = ap.parse_args()
    rom = (ROOT / "baserom.gba").read_bytes()
    if args.check:
        problems = check(rom)
        for p in problems:
            print("gap_functions:", p)
        n = len(json.loads((ROOT / "analysis" / "functions.json").read_text())["functions"])
        print(f"gap_functions: {'INCOMPLETE' if problems else 'complete'}: {n} functions"
              f" cover the code region 0x{ROM_BASE:08X}..0x{LIB_END:08X}")
        return 1 if problems else 0
    found = find(rom)
    if args.json:
        print(json.dumps(found, indent=1))
    else:
        print(f"gap_functions: {len(found)} functions, ~{sum(f['size'] for f in found):,} bytes")
    if args.seeds:
        text = SEEDS.read_text()
        kept: set[int] = set()
        if SEED_HDR in text:  # keep earlier passes' seeds, add this pass's
            kept = {int(h, 16) for h in re.findall(r"^thumb_func 0x([0-9A-Fa-f]+)", text[text.index(SEED_HDR):], re.M)}
            text = text[: text.index(SEED_HDR)].rstrip("\n") + "\n"
        have = set(re.findall(r"^thumb_func 0x([0-9A-Fa-f]+)", text, re.M))
        have = {int(h, 16) for h in have}
        # A seed that Luvdis code loads as a literal (`ldr rN, sub_X`) is a pool
        # word, not a function: drop it (only visible after generate_asm.py).
        pooled = {
            int(m, 16)
            for p in (ROOT / "asm" / "nonmatchings").glob("sub_*.s")
            for m in re.findall(r"\bldr\s+r\d+,\s*sub_([0-9A-F]{8})\b", p.read_text())
        }
        inside = set(inside_registered(rom)) | find.swallowed
        kept -= inside
        if inside:
            print("gap_functions: dropped seeds inside another function:", ", ".join(f"0x{a:X}" for a in sorted(inside)))
        new = [f["addr"] for f in found if f["addr"] not in have | kept and f["addr"] not in pooled]
        seeds = sorted((kept - have - pooled) | set(new))
        text += "\n" + SEED_HDR + "\n" + "".join(f"thumb_func 0x{a:X}\n" for a in seeds)
        SEEDS.write_text(text)
        print(f"gap_functions: {len(new)} new seed(s), {len(seeds)} in {SEEDS.relative_to(ROOT)}")
    if args.readme:
        print("README remaining-functions section retired; "
              "see the status table / docs/decomp-functions.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
