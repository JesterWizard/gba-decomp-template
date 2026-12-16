#!/usr/bin/env python3
"""Create a worker brief directory for one or more functions.

    python3 tools/decomp/make_brief.py <round> <fn> [fn...]

Writes build/<round>/<fn>/ with:
  full.s       — the retail/nonmatching asm listing (when present)
  siblings.txt — closest matched functions (find_siblings.py)
  BRIEF.md     — task summary, commands, and rules

This used to live only under build/ and was lost whenever that tree was
cleaned; keeping it in tools/ makes it available to every worker.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "decomp"))

import match_function as mf  # noqa: E402

BRIEF = """# {fn} — worker brief

| | |
|--|--|
| ROM | `0x{addr:08X}` |
| Size | {size} bytes |

## Your job

Decompile this function to **byte-identical semantic C** (`match_function.py` -> MATCH).
Work only in this directory. `best.c` is the candidate; keep `vN.c` variants.

## Commands

```bash
python3 tools/decomp/find_siblings.py {fn} -n 5
python3 tools/decomp/family.py {fn}
python3 tools/decomp/disasm_fn.py {fn}
python3 tools/decomp/match_function.py {fn} build/{round}/{fn}/best.c --insn
```

## Rules

- Only write under this directory; no tracked edits.
- No git / make / integrate / park / permuter; never recursive-grep the repo.
- Keep `/* match-compiler: old_agbcc */` in `best.c`.
- Read `docs/lessons/agbcc-matching-tricks.md` (or grep `tricks-index.md`) when stuck.
- Finish with `RESULT.md` and a STATUS/score/best.c reply.

## Siblings

See `siblings.txt`: copying a matched sibling's shape is the fastest route.
"""


def one(round_name: str, fn: str) -> Path:
    out = ROOT / "build" / round_name / fn
    out.mkdir(parents=True, exist_ok=True)

    asm = None
    for base in ("nonmatchings", "matchings"):
        p = ROOT / "asm" / base / f"{fn}.s"
        if p.is_file():
            asm = p
            break
    if asm:
        (out / "full.s").write_text(asm.read_text())

    try:
        sib = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "decomp" / "find_siblings.py"), fn, "-n", "5"],
            cwd=str(ROOT), capture_output=True, text=True, timeout=300,
        ).stdout
    except Exception as exc:  # noqa: BLE001
        sib = f"find_siblings failed: {exc}\n"
    (out / "siblings.txt").write_text(sib)

    size = mf.reference_size(fn)
    addr = int(fn.replace("sub_", ""), 16)
    text = BRIEF.format(fn=fn, addr=addr, size=size, round=round_name)

    # Shared context: is the address already solved under another name, and what
    # mechanisms closed recent neighbours?
    try:
        import dupcheck

        dups = dupcheck.lookup(dupcheck.build_index(), fn)
    except Exception:  # noqa: BLE001
        dups = []
    if dups:
        semantic = [d for d in dups if d["kind"] == "semantic"]
        if semantic:
            block = [
                "## STOP — already matched in this tree",
                "",
                *[f"- `{d['file']}` (**semantic**, {d['symbol']})" for d in semantic],
                "",
                "Verify with `match_function.py` and report a duplicate; do not re-decompile.",
                "",
            ]
            text += "\n".join(block)
            print(f"{fn}: WARNING already matched as {semantic[0]['symbol']}")
        else:
            names = ", ".join(f"`{d['symbol']}`" for d in dups)
            text += (
                "## Known name\n\n"
                f"This address already has an opcode stub named {names}. The readable\n"
                f"seed may exist as `src/decompiled/{Path(dups[0]['file']).stem}.c`; check\n"
                "it before starting from the `sub_` seed. Naming is already decided.\n\n"
            )

    try:
        import harvest_results

        levers = harvest_results.brief(fn)
        if levers:
            text += "\n" + levers + "\n"
    except Exception:  # noqa: BLE001
        pass

    try:
        import tried_ledger

        tried = tried_ledger.brief(fn)
        if tried:
            text += "\n" + tried + "\n"
    except Exception:  # noqa: BLE001
        pass

    try:
        import lever_router

        sig = lever_router.summary(fn)
        if sig:
            text += "\n" + sig + "\n"
    except Exception:  # noqa: BLE001
        pass

    (out / "BRIEF.md").write_text(text)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("round_name", help="e.g. round44")
    ap.add_argument("fns", nargs="+")
    a = ap.parse_args()
    for fn in a.fns:
        try:
            out = one(a.round_name, fn)
            print(f"{fn}: brief ready -> {out.relative_to(ROOT)}")
        except Exception as exc:  # noqa: BLE001
            print(f"{fn}: FAILED {exc}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
