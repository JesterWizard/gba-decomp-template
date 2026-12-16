#!/usr/bin/env python3
"""Family report: cluster unmatched functions around matched siblings.

When one function matches, its near clones usually match by copying the same idiom.
This tool finds those clusters from retail asm, so a worker can start from the closest
matched sibling instead of from scratch.

    python3 tools/decomp/family.py sub_080332D4          # siblings + cluster for one target
    python3 tools/decomp/family.py --clusters -n 12      # biggest unresolved families
    python3 tools/decomp/family.py --write               # docs/decomp-families.md

Similarity is a weighted mix of
  * shared `bl` targets            (what the function calls)
  * shared literal-pool constants  (same globals/tables)
  * mnemonic sequence ratio        (same overall shape)
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

from asm_bytes import addr_from_name, retail_bytes  # noqa: E402
from insn_diff import disasm  # noqa: E402
import match_function as mf  # noqa: E402

CACHE = ROOT / "build" / "family_cache.json"
MATCHED = ROOT / "analysis" / "matched.json"

_MNEM = re.compile(r"^([a-z][a-z0-9]*)")
_LO, _HI = 0x02000000, 0x0A000000


def _bl_targets(data: bytes, base: int) -> set[int]:
    out = set()
    for i in range(0, len(data) - 3, 2):
        h1 = int.from_bytes(data[i:i + 2], "little")
        h2 = int.from_bytes(data[i + 2:i + 4], "little")
        if (h1 & 0xF800) != 0xF000 or (h2 & 0xF800) != 0xF800:
            continue
        s = (h1 >> 10) & 1
        j1 = (h2 >> 13) & 1
        j2 = (h2 >> 11) & 1
        i1 = 1 - (j1 ^ s)
        i2 = 1 - (j2 ^ s)
        off = (s << 24) | (i1 << 23) | (i2 << 22) | ((h1 & 0x3FF) << 12) | ((h2 & 0x7FF) << 1)
        if off >= 1 << 25:
            off -= 1 << 26
        target = (base + i + 4 + off) & 0xFFFFFFFF
        if 0x08000000 <= target < 0x0A000000:
            out.add(target)
    return out


def _pool_words(data: bytes) -> set[int]:
    out = set()
    for i in range(0, len(data) - 3, 4):
        w = int.from_bytes(data[i:i + 4], "little")
        if _LO <= w < _HI:
            out.add(w)
    return out


def signature(name: str) -> dict:
    size = mf.reference_size(name)
    base = addr_from_name(name)
    data = retail_bytes(name, size)
    return {"size": size, "calls": sorted(_bl_targets(data, base)),
            "consts": sorted(_pool_words(data)), "mnems": []}


def load_cache() -> dict:
    if CACHE.exists():
        try:
            return json.loads(CACHE.read_text())
        except Exception:
            return {}
    return {}


def save_cache(cache: dict) -> None:
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(cache))


def sig_of(name: str, cache: dict) -> dict:
    if name not in cache:
        cache[name] = signature(name)
    return cache[name]


def jaccard(a, b) -> float:
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return 1.0
    return len(sa & sb) / len(sa | sb)


def ratio(a, b) -> float:
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio()


def score(a: dict, b: dict) -> float:
    return 0.65 * jaccard(a["calls"], b["calls"]) + 0.35 * jaccard(a["consts"], b["consts"])


def matched_functions() -> dict[str, str]:
    rows = json.loads(MATCHED.read_text())
    rows = rows.get("functions", rows) if isinstance(rows, dict) else rows
    out = {}
    for r in rows:
        if r.get("kind") != "semantic":
            continue
        src = r.get("src")
        if src and r.get("name", "").startswith("sub_"):
            out[r["name"]] = src
    return out


def best_siblings(name: str, matched: dict[str, str], cache: dict, n: int = 5):
    me = sig_of(name, cache)
    ranked = []
    for other in matched:
        if other == name:
            continue
        s = score(me, sig_of(other, cache))
        ranked.append((s, other))
    ranked.sort(reverse=True)
    return ranked[:n]


def clusters(matched: dict[str, str], cache: dict, limit: int = 20):
    """Unmatched functions grouped by their best matched sibling (size >= 2)."""
    drafts = {p.stem for p in (ROOT / "src" / "decompiled").glob("sub_*.c")}
    groups: dict[str, list[tuple[float, str, int]]] = {}
    for name in sorted(drafts):
        if name in matched:
            continue
        ranked = best_siblings(name, matched, cache, n=1)
        if not ranked:
            continue
        s, sib = ranked[0]
        if s < 0.45:
            continue
        groups.setdefault(sib, []).append((s, name, sig_of(name, cache)["size"]))
    out = [(sib, sorted(v, reverse=True)) for sib, v in groups.items() if len(v) >= 2]
    out.sort(key=lambda kv: (-len(kv[1]), -kv[1][0][0]))
    return out[:limit]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("fn", nargs="?")
    ap.add_argument("--clusters", action="store_true")
    ap.add_argument("-n", type=int, default=5)
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()

    cache = load_cache()
    matched = matched_functions()

    if a.clusters or a.write:
        groups = clusters(matched, cache, limit=40)
        lines = ["# Unresolved function families", "",
                 "Unmatched functions grouped by their closest matched sibling. Start from the",
                 "sibling's `src/matched` file and copy its idiom; probe the rest of the group",
                 "with the same lever. Generated by `tools/decomp/family.py --write`.", ""]
        for sib, members in groups:
            lines.append(f"## {sib}  ({len(members)} unmatched)")
            lines.append(f"seed: `{matched[sib]}`")
            for s, name, size in members:
                lines.append(f"- `{name}` ({size} B, similarity {s:.2f})")
            lines.append("")
        text = "\n".join(lines)
        if a.write:
            (ROOT / "docs" / "decomp-families.md").write_text(text)
            print("wrote docs/decomp-families.md", len(groups), "families")
        else:
            print(text)
        save_cache(cache)
        return 0

    if not a.fn:
        ap.error("give a function or --clusters/--write")
    name = a.fn
    print(f"{name}: {sig_of(name, cache)['size']} B")
    print("\nclosest matched siblings:")
    for s, sib in best_siblings(name, matched, cache, a.n):
        print(f"  {s:.3f}  {sib}  {matched[sib]}")
    print("\nfamily probes (unmatched, same best sibling):")
    top = best_siblings(name, matched, cache, 1)
    if top:
        s, sib = top[0]
        # list unmatched whose best sibling is the same
        drafts = sorted(p.stem for p in (ROOT / "src" / "decompiled").glob("sub_*.c"))
        for other in drafts:
            if other == name or other in matched:
                continue
            r = best_siblings(other, matched, cache, 1)
            if r and r[0][1] == sib and r[0][0] >= 0.45:
                print(f"  {r[0][0]:.3f}  {other}")
    save_cache(cache)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
