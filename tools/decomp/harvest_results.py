#!/usr/bin/env python3
"""Harvest the reusable mechanisms out of worker RESULT.md files.

Every round writes `build/<round>/<fn>/RESULT.md` with a "what made it match"
section, and `build/` is gitignored and wiped by `make clean` — so the single
most valuable output of a round (the *why*) normally dies with it.  What
survives in the lessons doc is whatever someone remembered to copy.

This tool extracts those mechanism paragraphs into a durable, searchable
ledger:

    python3 tools/decomp/harvest_results.py            # rebuild the ledger
    python3 tools/decomp/harvest_results.py --top 12   # newest mechanisms
    python3 tools/decomp/harvest_results.py --grep s64 # search mechanisms
    python3 tools/decomp/harvest_results.py --brief sub_08052490  # for a brief

Writes `docs/decomp-levers.json` (machine) and `docs/lessons/lever-ledger.md`
(human).  `make_brief.py` calls `--brief` so every new worker starts from the
mechanisms that closed recent neighbours instead of rediscovering them.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "docs" / "decomp-levers.json"
DOC = ROOT / "docs" / "lessons" / "lever-ledger.md"

HEADING_RE = re.compile(r"^(#{2,4})\s+(.*)$")
ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
SCORE_RE = re.compile(r"(\d+)\s*/\s*(\d+)\s*bytes")

#: Headings that carry mechanisms rather than prose/verification logs.
MECHANISM_HEADING = re.compile(
    r"(what (made|worked|closed|fixed)|key (fix|finding|change|lever)|"
    r"root cause|mechanism|levers?\b|why it|fixes|what it took|"
    r"final shape|load[- ]bearing|result|summary|lesson)",
    re.I,
)

#: Trigger words that make a bare bullet worth keeping even under another heading.
TRIGGER = re.compile(
    r"\b(s64|s32|u16|u8|qimode|himode|simode|subreg|cse|gcse|regmove|"
    r"regalloc|priority|giv|reduc|combine|hoist|pre\b|bitfield|"
    r"dead|duplicate|truncat|re-?trunc|statement expression|"
    r"do \{|while \(0\)|fresh target|pass-?through|field|struct|"
    r"forced?|forces|prevents|stops|keeps|blocks|survives|emits?)\b",
    re.I,
)

#: Coarse buckets for the human doc. First match wins.
BUCKETS = [
    ("Type width / mode forcing", r"\b(s64|s32|u8|u16|qimode|himode|simode|subreg|bitfield|truncat|re-?trunc|mode)\b"),
    ("Register allocation / priority", r"\b(regmove|regalloc|allocno|priority|global alloc|colour|color|register)\b"),
    ("CSE / GCSE / combine", r"\b(cse|gcse|combine|pre\b|hoist|fold)\b"),
    ("Loops / givs / strength reduction", r"\b(giv|loop|strength|reduc|biv|do \{|while)\b"),
    ("Addressing / offsets / immediates", r"\b(offset|address|immediate|literal|mask|0x[0-9a-f]{2,}|pointer)\b"),
    ("Call / argument / prologue shape", r"\b(call|arg|prologue|stack|signature|return|typed)\b"),
]


def _clean(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^[\s:—-]+", "", text)
    return text


def _items(body: list[str]) -> list[str]:
    """Split a section body into bullet/numbered items or paragraphs."""
    items: list[str] = []
    cur: list[str] = []
    for line in body:
        if not line.strip():
            if cur:
                items.append(" ".join(cur))
                cur = []
            continue
        m = ITEM_RE.match(line)
        if m:
            if cur:
                items.append(" ".join(cur))
            cur = [m.group(1)]
        elif line.lstrip().startswith(("```", "|", "->")):
            # code fences / tables / command echoes are not mechanisms
            if cur:
                items.append(" ".join(cur))
                cur = []
        else:
            cur.append(line.strip())
        if len(" ".join(cur)) > 900:
            items.append(" ".join(cur))
            cur = []
    if cur:
        items.append(" ".join(cur))
    return [_clean(i) for i in items if _clean(i)]


def parse(path: Path) -> dict | None:
    text = path.read_text(errors="replace")
    fn = path.parent.name
    lines = text.splitlines()
    score_m = SCORE_RE.search(text)
    score = f"{score_m.group(1)}/{score_m.group(2)}" if score_m else ""
    status = "match" if re.search(r"STATUS:\s*\**\s*MATCH", text, re.I) else "unmatched"
    if re.search(r"STATUS:\s*\**\s*(NOT MATCHED|UNMATCHED|DIFF)", text, re.I):
        status = "unmatched"

    items: list[str] = []
    in_section = False
    body: list[str] = []
    for line in lines:
        h = HEADING_RE.match(line)
        if h:
            if in_section:
                items.extend(_items(body))
            in_section = bool(MECHANISM_HEADING.search(h.group(2)))
            body = []
            continue
        if in_section:
            body.append(line)
    if in_section:
        items.extend(_items(body))

    # Keep trigger-word bullets from anywhere when the sections were thin.
    if len(items) < 2:
        for line in lines:
            m = ITEM_RE.match(line)
            if m and TRIGGER.search(m.group(1)):
                items.append(_clean(m.group(1)))

    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        key = re.sub(r"[^a-z0-9]+", " ", item.lower())[:120]
        if key in seen or len(item) < 30:
            continue
        seen.add(key)
        out.append(item)
    if not out:
        return None
    return {
        "function": fn,
        "round": path.parent.parent.name,
        "status": status,
        "score": score,
        "source": str(path.relative_to(ROOT)),
        "mechanisms": out[:12],
    }


def build() -> list[dict]:
    entries = []
    for path in sorted(ROOT.glob("build/**/RESULT.md")):
        try:
            row = parse(path)
        except OSError:
            continue
        if row:
            entries.append(row)
    entries.sort(key=lambda e: (e["round"], e["function"]))
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps({"entries": entries}, indent=1) + "\n")
    return entries


def load() -> list[dict]:
    if LEDGER.is_file():
        try:
            return json.loads(LEDGER.read_text()).get("entries") or []
        except json.JSONDecodeError:
            return []
    return build()


def bucket_of(text: str) -> str:
    for label, pat in BUCKETS:
        if re.search(pat, text, re.I):
            return label
    return "Other shapes"


def write_doc(entries: list[dict]) -> None:
    grouped: dict[str, list[tuple[str, str]]] = {}
    for e in entries:
        for mech in e["mechanisms"]:
            grouped.setdefault(bucket_of(mech), []).append((e["function"], mech))
    lines = [
        "# Lever ledger",
        "",
        "Mechanisms extracted from worker `RESULT.md` files, grouped by compiler",
        "pass. Generated by `tools/decomp/harvest_results.py` — do not edit by hand;",
        "add a RESULT.md instead. `make_brief.py` quotes the newest entries to every",
        "new worker.",
        "",
        f"{len(entries)} results, {sum(len(e['mechanisms']) for e in entries)} mechanisms.",
        "",
    ]
    for label, _pat in BUCKETS + [("Other shapes", "")]:
        rows = grouped.get(label) or []
        if not rows:
            continue
        lines.append(f"## {label}")
        lines.append("")
        seen = set()
        for fn, mech in rows:
            key = re.sub(r"[^a-z0-9]+", " ", mech.lower())[:100]
            if key in seen:
                continue
            seen.add(key)
            lines.append(f"- **`{fn}`** — {mech}")
        lines.append("")
    DOC.parent.mkdir(parents=True, exist_ok=True)
    DOC.write_text("\n".join(lines))


def brief(fn: str, limit: int = 6) -> str:
    """Markdown block of recent mechanisms for a worker brief."""
    entries = load()
    if not entries:
        return ""
    # Prefer mechanisms that mention the same registers/mnemonics family; fall
    # back to the newest matches.
    recent = [e for e in reversed(entries) if e["status"] == "match"][:limit]
    if not recent:
        return ""
    lines = ["## Recent mechanisms (from other workers)", ""]
    for e in recent:
        lines.append(f"- **`{e['function']}`** ({e['score']}) — {e['mechanisms'][0]}")
    lines.append("")
    lines.append("Full index: `docs/lessons/lever-ledger.md`.")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--top", type=int, default=0, help="print the N newest mechanisms")
    ap.add_argument("--grep", help="print mechanisms matching this regex")
    ap.add_argument("--brief", metavar="FN", help="print the brief block for a function")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    entries = build()
    write_doc(entries)
    if not args.quiet:
        print(f"harvested {len(entries)} RESULT.md file(s), "
              f"{sum(len(e['mechanisms']) for e in entries)} mechanisms")
        print(f"wrote {LEDGER.relative_to(ROOT)} and {DOC.relative_to(ROOT)}")

    if args.grep:
        pat = re.compile(args.grep, re.I)
        for e in entries:
            for mech in e["mechanisms"]:
                if pat.search(mech):
                    print(f"\n{e['function']} ({e['score']}): {mech}")
    if args.top:
        flat = [(e["function"], e["score"], m) for e in entries for m in e["mechanisms"]]
        for fn, score, mech in flat[-args.top:]:
            print(f"\n{fn} ({score}): {mech}")
    if args.brief:
        print()
        print(brief(args.brief))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
