# Lessons index — what to read, and which file wins

The repo has accumulated several generations of worker instructions. This index is the
map; the **canonical worker contract is [`worker-playbook.md`](worker-playbook.md)**.

## Precedence

1. **`worker-playbook.md`** — mode, output dir, allowed actions, stop conditions, style,
   link safety. If anything else disagrees about worker behavior, the playbook wins.
2. **Your assignment prompt** — selects bounded vs long-form mode and names the function
   and output directory.
3. **`CLAUDE.md`** — project rules for the lead/integrator (tracked edits, `make`,
   commits, PRs) and the default batch loop.
4. **Everything below** — reference material. Old stop rules, model tiers, and output
   paths in these files are historical; do not treat them as instructions.

## Start here

| File | Use |
|---|---|
| [`worker-playbook.md`](worker-playbook.md) | **Canonical worker contract.** Read first. |
| [`fast-loop.md`](fast-loop.md) | Tool timing, batched sweeps, compiler flags/fixups. |
| [`sweep-playbook.md`](sweep-playbook.md) | Sweep tool table. Ignore its historical tier caps. |
| [`haiku-opus-recipe.md`](haiku-opus-recipe.md) | Symptom → lever lookup (categories A–H). Ignore its 30-compile stop rule. |
| [`agbcc-matching-tricks.md`](agbcc-matching-tricks.md) | Long-form codegen reference. Search via [`tricks-index.md`](tricks-index.md), do not read whole. |
| [`lever-ledger.md`](lever-ledger.md) | Generated mechanism ledger harvested from `RESULT.md` files. |

## Historical / background (levers yes, process no)

| File | Status |
|---|---|
| [`agent-playbook.md`](agent-playbook.md) | Tiered Haiku/Sonnet/Opus experiment. Budget caps and parking are superseded by the playbook. |
| [`wave-worker-brief.md`](wave-worker-brief.md) | Old wave-container brief. Its `src/decompiled/` output path and 5-function assignment are superseded. |
| [`unlimited-worker-brief.md`](unlimited-worker-brief.md) | Kept as a pointer for old prompts; the canonical file is `worker-playbook.md`. |
| [`workflow.md`](workflow.md) | Lead/integrator history (permuter, `make compare`, batch planning). Worker rules are in the playbook. |

## Enforcement

`make check-instructions` (CI: `python3 tools/check_instructions.py`) verifies this
contract: canonical files/links exist, no legacy-brief references, no stale pre-rename draft
paths, and no universal 60s/one-attempt rule outside a bounded/historical context.

## Generated — do not hand-edit

- [`tricks-index.md`](tricks-index.md) (`tools/decomp/tricks_index.py`)
- [`lever-ledger.md`](lever-ledger.md) (`tools/decomp/harvest_results.py`)
