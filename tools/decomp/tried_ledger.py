#!/usr/bin/env python3
"""Per-function "already tried" ledger, harvested from worker RESULT.md files.

`harvest_results.py` shares successful mechanisms across functions. This is the
other half: it collects the *dead ends* for each individual function so a later
worker is told what has already been ruled out before it burns another 4,000
compiles re-deriving it.

    python3 tools/decomp/tried_ledger.py             # build docs/decomp-tried.json
    python3 tools/decomp/tried_ledger.py sub_0804A228  # print one function

`make_brief.py` injects the top entries into every new worker brief.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "decomp"))

import harvest_results as hr  # noqa: E402

OUT = ROOT / "docs" / "decomp-tried.json"

DEAD_SECTION = re.compile(
    r"(dead[- ]?end|rejected|exhausted|failed|non-?viable|not viable|"
    r"no improvement|does not work|what didn't|what failed|tried and|"
    r"dead ends|all variants|plateau|blocked)",
    re.I,
)


def build() -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    for path in sorted(ROOT.glob("build/**/RESULT.md")):
        fn = path.parent.name
        try:
            lines = path.read_text(errors="replace").splitlines()
        except OSError:
            continue
        items: list[str] = []
        body: list[str] = []
        in_section = False
        for line in lines:
            h = hr.HEADING_RE.match(line)
            if h:
                if in_section:
                    items.extend(hr._items(body))
                in_section = bool(DEAD_SECTION.search(h.group(2)))
                body = []
                continue
            if in_section:
                body.append(line)
        if in_section:
            items.extend(hr._items(body))

        # Bullets with an explicit rejected/outcome marker anywhere in the file.
        if len(items) < 2:
            for line in lines:
                m = hr.ITEM_RE.match(line)
                if m and re.search(r"\b(failed|rejected|regress|no gain|worse|dead end|did not)\b", m.group(1), re.I):
                    items.append(hr._clean(m.group(1)))

        seen: set[str] = set()
        clean: list[str] = []
        for item in items:
            key = re.sub(r"[^a-z0-9]+", " ", item.lower())[:110]
            if key in seen or len(item) < 20:
                continue
            seen.add(key)
            clean.append(item[:300])
        if clean:
            result.setdefault(fn, [])
            for item in clean:
                if item not in result[fn]:
                    result[fn].append(item)
            result[fn] = result[fn][:20]

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    return result


def load() -> dict[str, list[str]]:
    if OUT.is_file():
        try:
            return json.loads(OUT.read_text())
        except json.JSONDecodeError:
            pass
    return build()


def brief(fn: str, limit: int = 8) -> str:
    items = load().get(fn) or []
    if not items:
        return ""
    lines = ["## Already tried for this function", ""]
    for item in items[:limit]:
        lines.append(f"- {item}")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("function", nargs="?")
    ap.add_argument("--limit", type=int, default=8)
    args = ap.parse_args()

    data = build()
    print(f"tried_ledger: {len(data)} function(s) with recorded dead ends -> {OUT.relative_to(ROOT)}")
    if args.function:
        items = data.get(args.function) or []
        print(f"\n{args.function}: {len(items)} entries")
        for item in items[: args.limit]:
            print(f"- {item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
