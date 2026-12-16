#!/usr/bin/env python3
"""Turn Ghidra decompiler C (build/ghidra/<fn>.c, from ghidra_export.py) into
agbcc-ready candidate C in this project's conventions.

Ghidra-specific rewrites happen here (core types, param_N, <prefix>Ram<addr>
globals, `*(T *)(param + off)` field reads, func_0x calls, warnings); the shared
m2c_cleanup steps then name RAM symbols and synthesize arg structs.

  python3 tools/decomp/ghidra_cleanup.py sub_080CA5A0
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "build" / "ghidra"

sys.path.insert(0, str(ROOT / "tools" / "decomp"))
import m2c_cleanup as mc  # noqa: E402

_TYPES = [
    ("xunknown4", "u32"), ("xunknown2", "u16"), ("xunknown1", "u8"),
    ("uint4", "u32"), ("int4", "s32"), ("uint2", "u16"), ("int2", "s16"),
    ("uint1", "u8"), ("int1", "s8"), ("uint8", "u64"), ("int8", "s64"),
    ("float4", "f32"), ("bool", "u8"),
]
# Ghidra cannot express these in C that agbcc compiles
_REJECT = re.compile(r"\b(CONCAT\d+|SUB\d+|ZEXT\d+|SEXT\d+|unaff_\w+|in_\w+|extraout_\w+|"
                     r"halt_baddata|UNRECOVERED_JUMPTABLE|code\s*\*|CARRY\d|SCARRY\d|SBORROW\d|"
                     r"POPCOUNT|LZCOUNT|undefined\d*)\b")
_GLOBAL = re.compile(r"\b_*([a-z]*)Ram([0-9a-f]{8})\b")
_PARAM = re.compile(r"\bparam_(\d+)\b")
_FIELD = re.compile(r"\*\(\s*(u8|u16|u32|s8|s16|s32|u8\s*\*|u16\s*\*|u32\s*\*|void\s*\*)\s*\*\s*\)\s*"
                    r"\(\s*(arg\d+)\s*\+\s*(0x[0-9a-fA-F]+|\d+)\s*\)")
_FIELD0 = re.compile(r"\*\(\s*(u8|u16|u32|s8|s16|s32|u8\s*\*|u16\s*\*|u32\s*\*|void\s*\*)\s*\*\s*\)\s*(arg\d+)\b(?!\s*[\[+])")


def raw(function: str) -> str | None:
    p = RAW / f"{function}.c"
    return p.read_text() if p.is_file() else None


def _types(text: str) -> str:
    for g, ours in _TYPES:
        text = re.sub(rf"\b{g}\b", ours, text)
    text = re.sub(r"\btrue\b", "1", text)
    text = re.sub(r"\bfalse\b", "0", text)
    return text


def _globals(text: str) -> str:
    # `uRam03000268` is Ghidra's name for the global at 0x03000268: spell it as a
    # dereference so m2c_cleanup's RAM map names it.
    # A `p` in Ghidra's prefix means a pointer (`puRam..`, `pcRam..`).
    def repl(m: re.Match[str]) -> str:
        typ = "u8 *" if m.group(1).startswith("p") else "u32"
        return f"(*({typ} *)0x{m.group(2).upper()})"

    return _GLOBAL.sub(repl, text)


def _fields(text: str) -> str:
    """`*(T *)(argN + off)` -> M2C_FIELD(argN, T *, off), argN retyped `void *`."""
    used: set[str] = set()

    def repl(m: re.Match[str]) -> str:
        used.add(m.group(2))
        return f"M2C_FIELD({m.group(2)}, {m.group(1)} *, {m.group(3)})"

    text = _FIELD.sub(repl, text)
    text = _FIELD0.sub(lambda m: (used.add(m.group(2)), f"M2C_FIELD({m.group(2)}, {m.group(1)} *, 0)")[1], text)
    if used:
        sig_end = text.index("{") if "{" in text else len(text)
        sig, body = text[:sig_end], text[sig_end:]
        for a in used:
            sig = re.sub(rf"[\w\s\*]*?\b{a}\b(?=\s*[,)])", f"void *{a}", sig, count=1)
            sig = re.sub(r"\(\s*void \*", "(void *", sig)
            sig = re.sub(r",\s*void \*", ", void *", sig)
        text = sig + body
    return text


_ROM_DATA: set[int] | None = None


def _rom_data() -> set[int]:
    global _ROM_DATA
    if _ROM_DATA is None:
        txt = (ROOT / "include" / "data_symbols.h").read_text()
        _ROM_DATA = {int(a, 16) for a in re.findall(r"\bgData_(0[89][0-9A-F]{6})\b", txt)}
    return _ROM_DATA


def _addresses(text: str) -> str:
    """Ghidra prints `0x3002eb8`; m2c_cleanup's RAM map wants `0x03002EB8`.
    ROM data addresses become their declared gData_ symbol."""
    def repl(m: re.Match[str]) -> str:
        v = int(m.group(0), 16)
        if 0x02000000 <= v < 0x04000000:
            return f"0x{v:08X}"
        if 0x08000000 <= v < 0x0A000000 and v in _rom_data():
            return f"gData_{v:08X}"
        return m.group(0)

    text = re.sub(r"\(\s*(?:u8|void|const\s+u8)\s*\*\s*\)\s*(0x[89][0-9a-f]{6})\b",
                  lambda m: m.group(1), text)
    return re.sub(r"\b0x[0-9a-f]{7,8}\b", repl, text)


def ghidra_to_c(text: str, function: str) -> str | None:
    text = re.sub(r"/\*\s*WARNING.*?\*/", "", text, flags=re.S)
    if _REJECT.search(text):
        return None
    text = _types(text)
    text = _PARAM.sub(lambda m: f"arg{int(m.group(1)) - 1}", text)
    text = re.sub(r"\bfunc_0x([0-9a-f]{8})\b", lambda m: "sub_" + m.group(1).upper(), text)
    text = _globals(text)
    text = _addresses(text)
    text = _fields(text)
    text = re.sub(r"\(\s*void\s*\)\s*\{", "(void) {", text)
    text = re.sub(r"\n\s*\n", "\n", text)
    text = mc.cleanup_text(text, function)
    text = re.sub(r"&\(\*(\([^()]*\*\s*\))\s*(\w+)\)", r"\1\2", text)  # &(*(T *)X) -> (T *)X
    if re.search(r"M2C_FIELD|\bRam[0-9a-f]{8}", text):
        return None
    return text


def candidates(function: str) -> list[tuple[str, str]]:
    """(tag, body) list from the Ghidra export of `function`."""
    text = raw(function)
    if not text:
        return []
    out: list[tuple[str, str]] = []
    c = ghidra_to_c(text, function)
    if c:
        out.append(("ghidra-clean", c))
        fwd = mc.passthrough_args(c, function)
        if fwd:
            out.append(("ghidra-passthrough", fwd))
    return out


def main() -> int:
    for fn in sys.argv[1:]:
        for tag, body in candidates(fn) or [("none", "/* no candidate */\n")]:
            print(f"/* {fn}: {tag} */\n{body}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
