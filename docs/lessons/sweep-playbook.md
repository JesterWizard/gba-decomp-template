
> **Historical bounded pipeline.** The tier caps and "park/wall after 3 grids" below apply
> only to bounded packets. Long-form workers follow
> [worker-playbook.md](worker-playbook.md) and stop only at MATCH or proven exhaustion.

# Sweep playbook: knob sweeps, allocator reports, tiers and caps

Short hub for the cheap-matching loop. Longer background lives in
[agent-playbook.md](agent-playbook.md), [fast-loop.md](fast-loop.md) and
[haiku-opus-recipe.md](haiku-opus-recipe.md). This page records the rules
that decide *which* tool to use and *when to stop*.

## Tools

| Need | Command | Output |
|------|---------|--------|
| Try a grid of source knobs | `python3 tools/decomp/sweep_knobs.py <fn> spec.json -j 4` | `build/sweep/<fn>/best.c` + `best.label` (knob settings and match status) |
| Score an explicit list of variants | `python3 tools/decomp/test_variants.py <fn> template.c variants.txt` | `build/hot/<fn>/best.c` + `scores.tsv` |
| Explain a register miss | `python3 tools/decomp/alloc_report.py <fn> cand.c --top 12` | Registers ranked by `floor(log2(refs)) * refs / live_insns` |
| One-off match check | `python3 tools/decomp/match_function.py <fn> cand.c` | Byte score vs retail; `--insn` for the instruction diff |

`sweep_knobs.py` spec format (see its docstring): a prelude file, a body
template with `<<knob>>` tokens, a `knobs` map of option lists, and an optional
`subs` map that expands option names into source text. It refuses a grid
larger than `--max` (default 800) so a typo cannot start a runaway sweep.

Smoke test (2026-12-03): on the already-matched `sub_08045570`, the knob
`bound` with options `plain` / `cast` returns `bound=cast [matched 356/356]`,
which is the known match. Use it again after changing `test_variants` or the
compiler setup.

## Match-only scoring (no permuter for pure-C matches)

- The score that counts is `match_function` (bytes vs retail). Permuter
  output is not evidence of a match: earlier runs produced undefined
  behaviour (a side-effect assignment inside a call argument list) and
  misleading scores.
- Reject any candidate whose source has side effects inside call argument
  lists, even if it scores 100%. Rewrite it as separate statements first.
- Use the permuter only for a function that is already reduced to one
  remaining arithmetic or register diff, and only with a `PERM_` seed that
  the decompiler itself can read back.

## Tiers and caps (bounded mode only)

The pattern that produced the matches so far is cheap first, expensive only
on a stall. Numbers below are the working limits; change them in this file,
not in `CLAUDE.md`.

1. **Haiku** runs the sweep from a fixed brief (the recipe in
   [haiku-opus-recipe.md](haiku-opus-recipe.md)). One `sweep_knobs.py` grid per
   attempt, no free-form rewriting.
2. **Sonnet** takes a function only after Haiku's grid ends with the best
   score unchanged or a non-matching `size_mismatch`. One grid, then stop.
3. **Opus** does diagnosis only: `alloc_report.py` plus the `-dflg` dump, to
   name the register or ordering wall. It writes the diagnosis as a new knob
   or stops. Opus does not hand-search variants.

Per-function caps (stop and park, do not keep spending tokens):

- At most 3 sweep grids per tier per function.
- Promote a tier only after its cap is used up with no match.
- A function that is still a DIFF after all tiers goes to
  `tools/decomp/mark_wall.py` (with the `alloc_report.py` evidence) or to
  `park_wip.py`. Do not reopen it in the same session.

## Rules that hold at every tier

- A match is only a match when `make compare` also passes and
  `match_function` reports `matched N/N`. Do not commit on a partial score.
- Do not tune against the test harness (no hash checks, no edits to
  the scoring or cache files to get a number). The harness is the same for
  every tier.
- Record the winning label with the result (`best.label`) so the matched
  source can be traced back to its knob settings.
