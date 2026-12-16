# Worker playbook — canonical contract for decompilation agents

**This file is authoritative for any agent assigned one or more functions.** If another
lesson, brief, or Cursor rule disagrees about worker behavior, this file wins. Lead /
integrator rules (editing tracked files, `make compare`, integration, commits, PRs) live
in [`CLAUDE.md`](../../CLAUDE.md).

The whole job: turn one assigned function into byte-matching, readable C — or prove why
the remaining diff is unreachable — without touching repo state.

---

## 0. Pick your mode (the assignment says which)

| Mode | When | Budget | Stop with |
|---|---|---|---|
| **Bounded packet** | You were told "one attempt / 60s / batch of 5", or you ran `agent_packet.py --next` for quick triage | 60 s wall clock, one C write, one `match_function.py` attempt | MATCH, or park + notes |
| **Long-form worker** | You were given one function, a worktree, and an output dir (swarm / long-tail assignment) | No wall-clock cap | MATCH, or **proven** exhaustion |

If the assignment is ambiguous: a worktree + one function + an output dir means
**long-form**. A "batch of 5 / max 1 / park" instruction means **bounded**. Never
silently switch modes.

---

## 1. Contract

- Own exactly the function(s) in your assignment. Do not touch another function.
- Write your own files **only** inside the output directory named in the assignment
  (e.g. `build/<run>/<fn>/`). Tool-owned caches under `build/` (`build/hot`,
  `build/mutate`, sibling caches) are allowed. No tracked-file edits.
- The lead re-verifies your C, integrates it, runs `make compare`, updates the README,
  and opens/merges PRs. You never do those.
- Before starting, confirm the function is still unmatched:
  `python3 tools/decomp/dupcheck.py <fn>` (exit 1 means already matched) and
  `python3 tools/decomp/groups.py where <fn>`. If it is already semantic C, report
  `STATUS <fn> ALREADY-MATCHED <n>/<n>` and stop.

## 2. Never do these

- No tracked edits (`src/`, `include/`, `asm/`, `analysis/`, `docs/`, `README.md`,
  `tools/`).
- No state-changing `git` (read-only `git grep`/`git status` is fine), no `make`,
  `integrate_c.py`, `try_convert.py`, `park_wip.py`, `script_first.py`, or
  `permuter/auto.py`. The lead owns those.
- Do not attempt the permuter from a worker sandbox: POSIX semaphores are blocked
  (`SemLock: PermissionError`). If a permuter run is genuinely needed, say so in
  `RESULT.md`; the lead can run it.
- No recursive grep of the repo or `/` (it is huge).
- Do not pass `--record` to `match_function.py` (it writes a shared scores file).
- Do not run generators that write tracked files (`progress.py --write`, `analyze.py`,
  `document.py`, `tricks_index.py` without `--search`). The lead regenerates those.
- No test-harness tampering: never edit `match_function.py`, `test_variants.py`, the
  score cache, or compiler flags used by the scorer.

## 3. Order of work

0. Read the assignment, the packet (`agent_packet.py <fn> --permute-seconds 0` — the
   default can auto-run/integrate the permuter, which is lead-only), `family.py <fn>`, any saved draft
   (`src/decompiled/<fn>.c`, its `.md`), and any prior `RESULT.md`/`best.c` in your
   output dir. A saved draft is a **hypothesis**, not truth: re-measure it first.
1. Reconstruct the **semantics** from the asm / the closest matched sibling. Fix
   semantic bugs before tuning anything (widths, signedness, operand order, call order,
   conditional statements, wrong struct instance).
2. Get the function compiling, then byte-match with
   `python3 tools/decomp/match_function.py <fn> <your.c> --insn`.
3. Classify the diff before editing:
   - `REG_ONLY` — identical instruction stream, registers differ: allocator problem.
     Use `regalloc_report.py` / `alloc_report.py`; do **not** rewrite the logic.
   - `SAME_SIZE` — tuning: apply the known lever for the symptom.
   - `SIZE` — different length: usually needs a fresh draft copied from a matched
     sibling, not tuning (`size_pipeline.py`, `find_siblings.py`).
   `python3 tools/decomp/triage_diff.py <fn>` prints the class.
4. Apply the smallest measured change, then re-score. Keep `best.c`.
5. Batch the remaining hypotheses (section 5). Do not fall into one-tool-call-per-variant.

## 4. Compiler, flags, fixups

- Always score **both** compilers (`agbcc` and `old_agbcc`). If only `old_agbcc`
  matches, keep `/* match-compiler: old_agbcc */` as the first line.
- `/* match-flags: ... */` and `/* match-fixup: ... */` are opt-in last resorts. Use
  them only when the residual is exactly that one instruction-level difference, and
  only with names listed in [`fast-loop.md`](fast-loop.md).
- A byte-score gain from an unsafe fixup (`shift-in-place`, `byte-copy`) is **not**
  progress: it can hide live-value corruption. Only a zero-instruction-diff MATCH is a
  match.

## 5. Batch sweeps (this is where tokens are won)

- Score a whole family in **one** command:
  ```bash
  python3 tools/decomp/test_variants.py <fn> template.c variants.txt -j 2 --stop-on-zero
  ```
  `-j 2` because 8 workers share 8 cores. Generate 50–200 hypotheses around one lever;
  read one ranked table. Do not write one `.c` per hypothesis and call
  `match_function.py` for each.
- `mutate.py` is free search over retypes/casts/declaration moves:
  `python3 tools/decomp/mutate.py <fn> --budget 300 --jobs 2`.
- A custom `sweep.py` is fine, but it must print **only the top 5** and run once per
  family.
- Read `tricks-index.md` by symptom (`tricks_index.py --search "..."`), never the
  149 KB source. Read `lever-ledger.md` for a mechanism already measured elsewhere.
- Keep the closing reply to **8 lines max**; write the full evidence to `RESULT.md`.
  Do not paste C, score tables, or disassembly into chat.

## 6. Semantic style and link safety

Write like C, not like the listing:

- Real structs, arrays, loops, `switch`; locals named for roles; declarations at block
  start; C89/gnu89 (agbcc).
- Banned in semantic C: `register`, `register T x asm("rN")`, `asm volatile`, empty
  `asm("")`, register-named locals (`r3`, `r5`, `ip`). Inline `asm()` only for BIOS
  `swi` and naked Thumb/opcode wrappers.
- **`goto` boundary:** allowed for a genuine shared-tail/early-exit structure (for
  example `done`, `ret0`) when a matched sibling uses the same shape and structured C
  cannot express it without extra instructions. Banned when the label is copied from
  the listing (`loop:`, `_08040F0A`) or the only purpose is forcing register order.
- **Offset-cast boundary:** do not use `*(u16 *)((u8 *)p + off)` to reach a member of a
  typed object — add/use a struct. Typed pointer arithmetic over raw ROM/VRAM data
  arrays, and local packed overlay structs at a documented offset, are allowed when the
  access is genuinely unaligned/packed; comment why.
- **Address boundary:** never hardcode IWRAM/EWRAM (`0x02…`/`0x03…`) when
  `ram_map.h`/`data_symbols.h` has a name. ROM/VRAM constants may be spelled through
  the nearest existing symbol; prefer a real data symbol over a literal cast.
- **Symbols:** use the project's existing names. `_080XXXXX` is the link name for a
  ROM-gap veneer function (not `sub_080XXXXX`); `_09XXXXXX` is a raw ROM table;
  `gData_*` is declared data. NEVER invent a symbol. If one is missing, stop and report
  it to the lead — they add `SET_DATA`/`SET_ROM_DATA` plus an extern and regenerate the
  layout.
- A "MATCH" that references an undefined symbol is not linkable and will be rejected by
  the lead. Check `include/`, `asm/`, `src/`, and `analysis/symbols.json` before using a
  global.

## 7. Stop conditions

- **MATCH:** `match_function.py <fn> best.c --insn` reports 0 instruction diffs.
  Save `best.c`, and write `RESULT.md` whose first line is `MATCH <fn>`. The lead runs
  `make compare`.
- **EXHAUSTED:** you can state the exact residual diff, the deciding compiler pass,
  every variant family scored, and why the remaining levers are mutually exclusive.
  Save the best C, its score, and write `RESULT.md` first line `EXHAUSTED <fn>`.
- A plateau, a budget, or "no more ideas" is **not** exhaustion. In long-form mode,
  continue with a new measured family until the wall is proven. In bounded mode, park
  when the cap expires.
- Do not leave without a `RESULT.md`. A worker that dies with no terminal result is
  treated as failed and its work may be lost.

## 8. Reporting

`RESULT.md` first line is the machine-readable status. Then the score, compiler and any
flags/fixups, the decisive lever, the variants scored, and any symbol the lead must add.
Your final chat reply:

```
STATUS <fn> MATCH <matched>/<total>
```
or
```
STATUS <fn> EXHAUSTED <matched>/<total>
```
plus at most 7 lines of the same summary.

## 9. Where to look

| Need | Doc / tool |
|---|---|
| Assignment/packet | `agent_packet.py <fn>` (read-only seed; auto-tries shown) |
| Closest matched sibling | `family.py <fn>`, `find_siblings.py <fn>` |
| Diff class | `triage_diff.py <fn>`, `match_function.py --insn` |
| Register allocation | `regalloc_report.py`, `alloc_report.py` |
| Tool timing / fixups | [`fast-loop.md`](fast-loop.md) |
| Sweep tools | [`sweep-playbook.md`](sweep-playbook.md) — tool table only; ignore its tier caps |
| Historical lever tables | [`agent-playbook.md`](agent-playbook.md), [`haiku-opus-recipe.md`](haiku-opus-recipe.md) — levers yes, stop rules no |
| Codegen idioms | [`agbcc-matching-tricks.md`](agbcc-matching-tricks.md) via `tricks-index.md` |
| Measured mechanisms | [`lever-ledger.md`](lever-ledger.md) (generated) |
| Lead/integrator process | [`CLAUDE.md`](../../CLAUDE.md), [`workflow.md`](workflow.md) |

## Appendix — bounded packet checklist

Only when the assignment explicitly says bounded:

1. Start the clock; packet/permuter pre-work counts.
2. At most one C write and one `match_function.py` attempt.
3. MATCH → hand the C to the lead. DIFF or clock expired → park with notes
   (`park_wip.py` if you are the integrator; otherwise write candidate + `RESULT.md` to
   the assignment dir and report `EXHAUSTED <fn> <n>/<m>`).
4. Do not extend the permuter, open a second packet, or start another sweep family.

## Appendix B — assignment prompt template (orchestrator)

Give every worker the same shape. Only the placeholders change:

```text
You are a decompilation worker. Read docs/lessons/worker-playbook.md and follow it.
Function: <sub_080XXXXXX> (<bytes> bytes; saved draft: <path or "none">).
Worktree: <absolute path>. Output dir: <absolute path, e.g. build/<run>/<fn>/>.
Mode: <long-form | bounded>.
Known symbols you may call: <list, or "use only existing repo symbols">.
Do not edit tracked files, run git/make, integrate, park, or run the permuter.
Write only under the output dir. Stop at MATCH or proven exhaustion and write RESULT.md;
end your reply with the STATUS line. Keep the reply to 8 lines.
```

Rules for the orchestrator:

- Never assign the same function twice in one run; filter against merged HEAD and the
  current pending/in-flight set.
- Include a saved draft only if it is newer than the last integration; tell the worker to
  re-measure it.
- If a worker must report a missing link symbol, add it yourself
  (`SET_DATA`/`SET_ROM_DATA` + extern + `gen_rom_layout.py`) before integrating.
