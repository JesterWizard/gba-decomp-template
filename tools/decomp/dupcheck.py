#!/usr/bin/env python3
"""Detect functions that are already matched under a different file/symbol name.

`src/matched/` is keyed by *readable symbol* for most functions, so the
`sub_XXXXXXXX.c` path and the symbol path can both describe the same address.
When a queue entry names the `sub_` form, a worker can spend a whole round
re-deriving a function that is already in the tree (this happened with
`sub_08011300` == `HasMatchingBankCard.c`).

Every matched file carries a `// @ 0x08011300` (or `@ 0x...` in a comment)
annotation, so the index is cheap to build and cache.

    python3 tools/decomp/dupcheck.py sub_08011300
    python3 tools/decomp/dupcheck.py --all          # every remaining dup
    python3 tools/decomp/dupcheck.py --write        # docs/decomp-duplicates.md

Exit status is 1 when the first named function is already matched elsewhere,
so `make_brief.py` and dispatch scripts can refuse to spend a worker on it.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "decomp"))

MATCHED_DIR = ROOT / "src" / "matched"
CACHE = ROOT / "build" / "dup_index.json"
DOC = ROOT / "docs" / "decomp-duplicates.md"

ADDR_RE = re.compile(r"@\s*0x([0-9A-Fa-f]{8})")
# `sub_08011300 — HasMatchingBankCard` style header, or the C identifier itself.
SYM_RE = re.compile(r"^\s*(?:/\*+\s*)?(?:sub_[0-9A-Fa-f]{8}\s*[—-]\s*)?([A-Za-z_]\w*)\s*(?:\(|$)", re.M)


def _kind(path: Path) -> str:
    try:
        from opcode_stubs import file_kind

        return file_kind(path)
    except Exception:  # noqa: BLE001
        return "unknown"


def build_index(force: bool = False) -> dict[str, list[dict[str, str]]]:
    files = sorted(MATCHED_DIR.glob("*.c"))
    stamp = {"count": len(files), "mtime": max((p.stat().st_mtime for p in files), default=0.0)}
    if not force and CACHE.is_file():
        try:
            cached = json.loads(CACHE.read_text())
        except json.JSONDecodeError:
            cached = None
        if cached and cached.get("stamp") == stamp:
            return cached["index"]

    index: dict[str, list[dict[str, str]]] = {}
    for path in files:
        try:
            head = path.read_text(errors="replace")[:4000]
        except OSError:
            continue
        addrs = ADDR_RE.findall(head)
        if not addrs:
            continue
        name = path.stem
        entry = {"file": str(path.relative_to(ROOT)), "symbol": name, "kind": _kind(path)}
        for addr in addrs:
            index.setdefault(addr.lower(), []).append(entry)
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps({"stamp": stamp, "index": index}, indent=1))
    return index


def lookup(index: dict[str, list[dict[str, str]]], fn: str) -> list[dict[str, str]]:
    """Matched definitions for `fn`, excluding the file that *is* `fn`."""
    if not fn.startswith("sub_"):
        return []
    addr = fn[4:].lower()
    return [e for e in index.get(addr, []) if Path(e["file"]).stem != fn]


def _remaining() -> list[tuple[str, int]]:
    try:
        import progress

        return [(name, size) for name, _score, _status, size in progress._remaining_unmatched()]
    except Exception:  # noqa: BLE001
        return []


def fix_manifest(index: dict[str, list[dict[str, str]]]) -> int:
    """Point manifest entries at a semantic file already present at their address.

    A function is sometimes decompiled into a readable file before the manifest
    entry is repointed, so `progress.py` keeps counting it as an opcode stub.
    Only entries whose current `src` is missing or non-semantic are touched, and
    only when a semantic file at the same address exists and defines that
    symbol.
    """
    manifest_path = ROOT / "analysis" / "matched.json"
    data = json.loads(manifest_path.read_text())
    fixed = 0
    for entry in data["functions"]:
        if entry.get("kind") == "semantic":
            continue
        src = entry.get("src") or ""
        if src and Path(src).is_file() and _kind(ROOT / src) == "semantic":
            continue
        for dup in index.get(str(entry.get("addr") or "").lower().replace("0x", ""), []):
            if dup["kind"] != "semantic":
                continue
            text = (ROOT / dup["file"]).read_text(errors="replace")
            if entry["name"] not in text:
                continue
            entry["src"] = dup["file"]
            entry["kind"] = "semantic"
            note = entry.get("note") or ""
            entry["note"] = (note + "; " if note else "") + f"registered from {Path(dup['file']).stem}"
            print(f"{entry['name']}: repointed to {dup['file']} ({dup['symbol']})")
            fixed += 1
            break
    if fixed:
        manifest_path.write_text(json.dumps(data, indent=2) + "\n")
        print(f"\nfixed {fixed} manifest entr{'y' if fixed == 1 else 'ies'}")
        print("next: python3 tools/decomp/gen_rom_layout.py && make compare")
    else:
        print("no manifest entries to fix")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("functions", nargs="*")
    ap.add_argument("--all", action="store_true", help="check every remaining queue function")
    ap.add_argument("--write", action="store_true", help="write docs/decomp-duplicates.md")
    ap.add_argument("--force", action="store_true", help="rebuild the index cache")
    ap.add_argument("--fix", action="store_true",
                    help="repoint manifest entries at the semantic file already in the tree")
    args = ap.parse_args()

    index = build_index(force=args.force)

    if args.fix:
        return fix_manifest(index)

    if args.all or args.write:
        hits = []
        for name, size in _remaining():
            dups = lookup(index, name)
            if dups:
                semantic = [d for d in dups if d["kind"] == "semantic"]
                hits.append((size, name, semantic or dups))
        hits.sort()
        for size, name, dups in hits:
            syms = ", ".join(f"`{d['symbol']}`" for d in dups)
            print(f"{name} ({size:5d} B) already matched as {syms}")
        if not hits:
            print("no duplicates: every remaining function has a single definition")
        if args.write:
            lines = [
                "# Duplicate / stale queue entries",
                "",
                "Functions still listed as remaining whose address is already matched",
                "under another `src/matched/` file. These cost a full worker round for",
                "nothing; delete the stale seed instead of decompiling it again.",
                "",
                "| function | bytes | already matched as | kind |",
                "|---|---|---|---|",
            ]
            for size, name, dups in hits:
                lines.append(
                    f"| `{name}` | {size} | "
                    + ", ".join(f"`{d['symbol']}`" for d in dups)
                    + f" | {dups[0]['kind']} |"
                )
            lines.append("")
            DOC.write_text("\n".join(lines))
            print(f"\nwrote {DOC.relative_to(ROOT)}")
        return 0

    if not args.functions:
        ap.error("name at least one function, or pass --all")

    rc = 0
    for fn in args.functions:
        dups = lookup(index, fn)
        if dups:
            rc = 1
            for d in dups:
                print(f"{fn}: ALREADY MATCHED as {d['symbol']} ({d['file']}, {d['kind']})")
        else:
            print(f"{fn}: no duplicate")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
