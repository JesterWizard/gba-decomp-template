#!/usr/bin/env python3
"""Generate knob combinations for one function body, score them, keep the best.

Replaces hand-written generator scripts. You give it:

  * a prelude (includes + prototypes), as a .c file ending before the body
  * a body template where each knob is written as <<name>>
  * a JSON spec of knob -> list of option strings

It writes every combination, runs test_variants.py (cached, both compilers,
parallel), then recovers which combination won and saves it with its label:

    build/sweep/<function>/best.c      the winning full source
    build/sweep/<function>/best.label  its knob settings and score

usage:
    python3 tools/decomp/sweep_knobs.py <function> <spec.json> [--max 800] [-j 4]

spec.json:
    {
      "prelude": "path/to/prelude.c",          # everything before the body
      "body":    "path/to/body_template.c",    # function text with <<knob>> tokens
      "knobs": {
        "bank_init": ["before", "after"],
        "count":     ["plain", "volatile"]
      },
      "subs": {                                 # optional literal replacements
        "plain":    "gDuelState.bank[bank].bankHeader.listCounts.wb.unk1C_w13",
        "volatile": "(*(volatile u32 *)&gDuelState.bank[bank].bankHeader.listCounts.w << 12) >> 25"
      }
    }

Option strings are inserted literally. If a knob's option is a key in "subs",
the substitution is applied, so bodies can stay short. Combinations are
capped by --max; the tool refuses to write more than that to avoid runaway
sweeps. Scoring is match_function only (test_variants). Do not use permuter
output as a pass criterion.
"""
from __future__ import annotations

import argparse
import itertools
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOKEN = re.compile(r"<<([A-Za-z_][A-Za-z0-9_]*)>>")


def load_spec(path: Path) -> dict:
    spec = json.loads(path.read_text())
    for key in ("prelude", "body", "knobs"):
        if key not in spec:
            raise SystemExit(f"spec is missing '{key}'")
    return spec


def render(body: str, assignment: dict[str, str], subs: dict[str, str]) -> str:
    def repl(m: re.Match) -> str:
        opt = assignment[m[1]]
        return subs.get(opt, opt)
    out = TOKEN.sub(repl, body)
    leftover = TOKEN.search(out)
    if leftover:
        raise SystemExit(f"unfilled knob <<{leftover[1]}>> in body template")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("function")
    ap.add_argument("spec", type=Path)
    ap.add_argument("--max", type=int, default=800, help="refuse to write more combinations than this")
    ap.add_argument("-j", "--jobs", type=int, default=4)
    args = ap.parse_args()

    spec = load_spec(args.spec)
    knobs: dict[str, list[str]] = spec["knobs"]
    subs: dict[str, str] = spec.get("subs", {})
    names = list(knobs)
    combos = list(itertools.product(*(knobs[n] for n in names)))
    if len(combos) > args.max:
        raise SystemExit(f"{len(combos)} combinations exceeds --max {args.max}; narrow the spec")

    prelude = (ROOT / spec["prelude"]).read_text() if not Path(spec["prelude"]).is_absolute() \
        else Path(spec["prelude"]).read_text()
    body_tpl = (ROOT / spec["body"]).read_text() if not Path(spec["body"]).is_absolute() \
        else Path(spec["body"]).read_text()

    out_dir = ROOT / "build" / "sweep" / args.function
    out_dir.mkdir(parents=True, exist_ok=True)
    template = out_dir / "template.c"
    template.write_text(prelude.rstrip() + "\n\n@@BODY@@\n")

    bodies, labels = [], []
    for combo in combos:
        assignment = dict(zip(names, combo))
        bodies.append(render(body_tpl, assignment, subs).rstrip())
        labels.append(" ".join(f"{n}={v}" for n, v in assignment.items()))
    variants = out_dir / "variants.txt"
    variants.write_text("\n---\n".join(bodies) + "\n")
    (out_dir / "labels.txt").write_text("\n".join(labels) + "\n")

    print(f"{len(combos)} combinations written to {out_dir}")
    cmd = [sys.executable, str(ROOT / "tools" / "decomp" / "test_variants.py"),
           args.function, str(template), str(variants), "-j", str(args.jobs)]
    run = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)
    tail = (run.stdout + run.stderr).strip().splitlines()[-3:]
    print("\n".join(tail))

    # test_variants writes the single best source; recover its label by text.
    best_src_path = ROOT / "build" / "hot" / args.function / "best.c"
    if not best_src_path.exists():
        print("no best.c written by test_variants; nothing saved")
        return 1
    best_src = best_src_path.read_text()
    winner = None
    for body, label in zip(bodies, labels):
        if body and body in best_src:
            winner = (body, label)
            break
    if winner is None:
        print("best.c does not contain any generated body verbatim; see build/hot/ for the table")
        return 1
    body, label = winner
    # scores.tsv row 1 is the best row: status matched/diff/... and bytes.
    scores = (ROOT / "build" / "hot" / args.function / "scores.tsv").read_text().splitlines()
    status = scores[1].split("\t")[2:5] if len(scores) > 1 else ["?", "?", "?"]
    summary = f"{label}  [{status[0]} {status[1]}/{status[2]}]"
    (out_dir / "best.c").write_text(best_src)
    (out_dir / "best.label").write_text(summary + "\n")
    print(f"best knobs: {summary}")
    print(f"saved: {out_dir / 'best.c'}")
    return 0 if status[0] == "matched" else 2


if __name__ == "__main__":
    raise SystemExit(main())
