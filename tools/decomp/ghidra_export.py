#!/usr/bin/env python3
"""Export Ghidra decompiler C for functions, as a second candidate source next to m2c.

Runs the native decompiler built by tools/decomp/ghidra_setup.sh (no Java) on
baserom.gba: every functions.json entry is mapped as a Thumb function, known
prototypes from include/*.h are declared, then each requested function is
decompiled.  Output: build/ghidra/<fn>.c (raw Ghidra C).

  python3 tools/decomp/ghidra_export.py                 # every unmatched function
  python3 tools/decomp/ghidra_export.py sub_080CA5A0    # just these
  python3 tools/decomp/ghidra_export.py --print sub_X   # print, do not write
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
GHIDRA = ROOT / "tools" / "ghidra"
DECOMP = GHIDRA / "Ghidra/Features/Decompiler/src/decompile/cpp/decomp_opt"
OUT = ROOT / "build" / "ghidra"
WORK = ROOT / "build" / "ghidra_work"
BASE = 0x08000000
THUMB_LO, THUMB_HI = 0x08000230, 0x080F23D0  # crt0 ARM code below, libgcc above
ARM_FUNCS = {0x080F1D78}
import os
LIB_END = int(os.environ.get("GBA_LIB_END", "0x080F270C"))  # per-game libgcc end; set GBA_LIB_END

# agbcc/GBA typedefs -> Ghidra core types
_TO_GHIDRA = {
    "u8": "uint1", "s8": "int1", "u16": "uint2", "s16": "int2",
    "u32": "uint4", "s32": "int4", "u64": "uint8", "s64": "int8",
    "vu8": "uint1", "vs8": "int1", "vu16": "uint2", "vs16": "int2",
    "vu32": "uint4", "vs32": "int4", "bool8": "uint1", "bool16": "uint2",
    "bool32": "uint4", "int": "int4", "unsigned int": "uint4", "char": "char",
    "short": "int2", "unsigned short": "uint2", "unsigned char": "uint1",
    "signed char": "int1", "long": "int4", "unsigned long": "uint4", "void": "void",
    "f32": "float4", "float": "float4",
}
_PROTO = re.compile(r"^\s*(?:extern\s+)?([A-Za-z_][\w\s\*]*?)\b([A-Za-z_]\w*)\s*\(([^()]*)\)\s*;", re.M)
_DEF = re.compile(r"^((?!static\b|return\b|if\b|else\b)[A-Za-z_][\w\s\*]*?\b[A-Za-z_]\w*\s*\([^()]*\))\s*\n?\s*\{", re.M)
_ALIAS = re.compile(r"^#define\s+(\w+)\s+(sub_[0-9A-F]{8})\s*$", re.M)


def functions() -> list[dict]:
    return json.load(open(ROOT / "analysis" / "functions.json"))["functions"]


def _gtype(t: str) -> str | None:
    t = re.sub(r"\b(const|volatile|extern|static|inline)\b", "", t).strip()
    stars = t.count("*")
    base = t.replace("*", "").strip()
    if stars:
        g = _TO_GHIDRA.get(base, "void") if not base.startswith("struct") else "void"
        if g == "void" and base not in ("void",):
            g = "void"
        return g + " " + "*" * stars
    return _TO_GHIDRA.get(base)


def prototypes() -> dict[str, str]:
    """sub_X -> Ghidra-syntax extern prototype, from every include/*.h."""
    out: dict[str, str] = {}
    alias = dict(_ALIAS.findall((ROOT / "include" / "symbols.h").read_text()))
    srcs = sorted((ROOT / "include").glob("*.h")) + sorted((ROOT / "src").glob("*.c"))
    for h in srcs:
        text = h.read_text(errors="replace")
        if h.suffix == ".c":  # definitions: `type name(params)\n{` -> prototype
            text = "\n".join(m.group(1) + ";" for m in _DEF.finditer(text))
        for m in _PROTO.finditer(text):
            ret, name, params = m.group(1).strip(), m.group(2), m.group(3).strip()
            name = alias.get(name, name)
            if not re.fullmatch(r"sub_[0-9A-F]{8}", name) or ret.startswith(("return", "typedef")):
                continue
            gr = _gtype(ret)
            if gr is None:
                continue
            gp = []
            ok = True
            if params and params != "void":
                for i, p in enumerate(params.split(",")):
                    p = p.strip()
                    if p == "...":
                        ok = False
                        break
                    pm = re.match(r"(.*?)([A-Za-z_]\w*)?$", p)
                    typ = pm.group(1) if pm.group(2) and pm.group(1).strip() else p
                    g = _gtype(typ)
                    if g is None:
                        ok = False
                        break
                    gp.append(f"{g} param_{i + 1}")
            if ok:
                out[name] = f"extern {gr} {name}({', '.join(gp) or 'void'});"
    return out


def patched_rom(rom: bytes) -> bytes:
    """`pop {.., rN}; bx rN` -> `pop {.., pc}; nop`.

    agbcc returns through a popped low register; Ghidra reads that `bx rN` as an
    unrecoverable indirect jump (and `bx lr` makes it return the popped lr).
    `pop {pc}` is the same return without the fake data flow."""
    b = bytearray(rom)
    for o in range(THUMB_LO - BASE + 2, THUMB_HI - BASE, 2):
        h = b[o] | b[o + 1] << 8
        if (h & 0xFFC7) == 0x4700:  # bx r0-r7
            rn = (h >> 3) & 7
            prev = b[o - 2] | b[o - 1] << 8
            if (prev & 0xFF00) == 0xBC00 and prev & (1 << rn):
                b[o - 2:o] = ((prev & ~(1 << rn)) | 0x100).to_bytes(2, "little")
                b[o:o + 2] = (0x46C0).to_bytes(2, "little")
    return bytes(b)


def build_image(fns: list[dict]) -> Path:
    WORK.mkdir(parents=True, exist_ok=True)
    img = WORK / "rom.xml"
    rom_path = ROOT / "baserom.gba"
    if img.is_file() and img.stat().st_mtime >= max(rom_path.stat().st_mtime, Path(__file__).stat().st_mtime):
        return img
    rom = patched_rom(rom_path.read_bytes())
    lines = ['<xml_savefile name="rom" target="ARM:LE:32:v4t:default" adjustvma="0">',
             '<binaryimage arch="ARM:LE:32:v4t:default">']
    chunk = 0x10000
    for o in range(0, len(rom), chunk):
        lines.append(f'<bytechunk space="ram" offset="0x{BASE + o:x}" readonly="true">')
        hx = rom[o:o + chunk].hex()
        lines += [hx[i:i + 64] for i in range(0, len(hx), 64)]
        lines.append("</bytechunk>")
    lines.append("</binaryimage></xml_savefile>")
    img.write_text("\n".join(lines) + "\n")
    return img


def head_commands(fns: list[dict], img: Path, protos: dict[str, str]) -> list[str]:
    cmds = [f"restore {img}", "option readonly on",
            f"set context TMode 1 [ram,0x{THUMB_LO:x}] [ram,0x{THUMB_HI - 1:x}]"]
    for f in fns:
        a = int(f["addr"], 16)
        if THUMB_LO <= a < LIB_END and a not in ARM_FUNCS:
            cmds.append(f"map fun r0x{a:x} {f['name']}")
    for name, proto in protos.items():
        cmds.append(f"parse line {proto}")
    return cmds


_PROMPT = "[decomp]> "


def run(targets: list[str], fns: list[dict], chunk: int = 150) -> dict[str, str]:
    env = dict(os.environ, SLEIGHHOME=str(GHIDRA))
    img = build_image(fns)
    head = head_commands(fns, img, prototypes())
    results: dict[str, str] = {}
    for i in range(0, len(targets), chunk):
        part = targets[i:i + chunk]
        body = []
        for t in part:
            body += [f"lo fu {t}", "decompile", "print C"]
        script = "\n".join(head + body + ["quit"]) + "\n"
        proc = subprocess.run([str(DECOMP)], input=script, capture_output=True, text=True,
                              env=env, timeout=1800)
        results.update(_parse(proc.stdout))
        missing = [t for t in part if t not in results]
        # a crash kills the rest of the chunk: redo the leftovers one at a time
        if missing and len(part) > 1:
            for t in missing:
                results.update(run([t], fns, chunk=1))
    return results


def _parse(stdout: str) -> dict[str, str]:
    out: dict[str, str] = {}
    current = None
    blocks = stdout.split(_PROMPT)
    for blk in blocks:
        first, _, rest = blk.partition("\n")
        m = re.match(r"lo fu (\S+)", first)
        if m:
            current = m.group(1)
            continue
        if first.strip() == "print C" and current and rest.strip():
            if "Execution error" not in rest and "Low-level ERROR" not in rest:
                out[current] = rest.strip() + "\n"
            current = None
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("names", nargs="*")
    ap.add_argument("--print", action="store_true")
    ap.add_argument("--all", action="store_true", help="every function, matched ones too")
    args = ap.parse_args()
    if not DECOMP.is_file():
        print("error: run tools/decomp/ghidra_setup.sh first", file=sys.stderr)
        return 1
    fns = functions()
    if args.names:
        targets = args.names
    else:
        targets = [f["name"] for f in fns
                   if (args.all or f["tier"] == "UNKNOWN")
                   and THUMB_LO <= int(f["addr"], 16) < THUMB_HI
                   and int(f["addr"], 16) not in ARM_FUNCS]
    res = run(targets, fns)
    if args.print:
        for t in targets:
            print(f"/* {t} */\n{res.get(t, '/* failed */')}")
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    for t, c in res.items():
        (OUT / f"{t}.c").write_text(c)
    print(f"ghidra_export: {len(res)}/{len(targets)} functions -> {OUT.relative_to(ROOT)}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
