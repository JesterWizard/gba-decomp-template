
> **Historical tiered-model experiment.** Budget caps, parking, and per-model routing are
> superseded by [worker-playbook.md](worker-playbook.md). The lever table and cost notes
> remain useful reference; long-form workers have no wall-clock cap.

# Matching playbook for cheaper sub-agents (Sonnet / Haiku)

Distilled from ~85 Opus agent runs (Nov 2026, PRs #276–#323): ~80 full matches, ~8 parked.
The goal is to move the mechanical 80% of that work onto cheaper models and save Opus for
the residual register-allocation fights.

## What actually produced the matches

Ranked by how often it was the decisive step:

| # | Step | Share of wins | Needs deep reasoning? |
|---|------|---------------|-----------------------|
| 1 | **Throw the mutate.py draft away and rewrite from the asm** | nearly all | No — read asm, write plain C |
| 2 | **Copy an already-matched sibling** with near-identical asm, change only the differing spots | ~25% (and the fastest: 4–7 tool calls) | No — needs a sibling *finder* |
| 3 | **Try `old_agbcc`** (`/* match-compiler: old_agbcc */`) | ~90% of final files | No |
| 4 | **Apply a known lever from the lessons table** for the diff symptom seen | most of the last 2–10% | Little, if the table is indexed by symptom |
| 5 | **Scripted variant sweeps** (types, decl order, statement order, operand order) | many | No — mechanical |
| 6 | **Permuter** on a cut-down standalone file | a handful of last-mile fixes | No — mechanical |
| 7 | **Compiler-internals diagnosis** (RTL dumps, `pri.py`, loop.c thresholds, PRE, regmove, cse) | the hard tail | **Yes** — the Opus-only part |

### Draft hygiene (do this first, every time)
Queued drafts are mostly mutate.py output and were often *wrong*, not just unmatched:
- scaffolding: `do { } while (0)` nests, unused locals, `m = 0x7F; m &= x` masks,
  mask-in-expression `(a & (m = 0x80))`;
- semantic bugs: `++dst; *dst = v` (off by one), `tile += 1` vs `tile++`, swapped statements,
  garbage like `>> field != 7`;
- hacks: `#define fn fn_hdr` name swaps, `gData_*_c` renames that zero literal pools,
  direct calls to libgcc `_call_via_rN` (`_080F23DC`).
Recorded queue scores were often stale (34/266 measured where 205 was recorded).

## Cost profile (the important finding)

- **Short runs won.** Sibling-copy matches took 35–50 s and 4–7 tool calls
  (sub_080E0DDC, sub_080B3A0C, sub_080E3574, sub_080E5BA4 v2).
- **Long runs mostly failed.** Every run over ~30 min (1 700–2 000 s, 280–330k tokens) ended
  parked: sub_08010A30, sub_0803123C, sub_080E282C, sub_0806EA1C. They stalled on a 1–14 byte
  register/operand-order diff and burned their budget on 2 000–9 000-variant sweeps.
- A few long runs did convert (sub_08027140, sub_0801C80C, sub_080B7464) — all via one
  non-obvious lever found from RTL/priority dumps.

**Implication for bounded packets:** cap budgets; park after the bounded attempt.
In long-form mode a plateau is not a stop — continue per
[worker-playbook.md](worker-playbook.md) until the remaining diff is proven closed.

## Proposed tiered pipeline

**Haiku (triage, per function, minutes):**
1. Re-measure the draft with both compilers; record the true score.
2. Strip scaffolding/hacks listed above; re-measure.
3. Run the sibling finder; if a matched sibling's asm differs in ≤ a few spots, report it.
4. Hand off with: true score, compiler, sibling (if any), instruction-diff spots.

**Sonnet (match attempt, bounded ~20–30 tool calls):**
1. Clean rewrite from asm, or copy the sibling and edit only the differing spots.
2. Instruction-level diff → look up each symptom in the lever table (below) → apply.
3. Run a bounded variant sweep (`tools/decomp/test_variants.py`) over the obvious axes.
4. If ≥ 98% and stuck: run the permuter for a fixed time on a cut-down file.
5. Stop and park with notes when the budget is spent.

**Opus (only for parked functions within ~1–2%):** compiler-internals diagnosis.

## Tooling gaps that would let cheaper models do more

Agents rebuilt these from scratch in nearly every run; making them standard repo tools
removes most of the per-run cost:
1. ~~Instruction-level diff~~ **done**: `match_function.py <fn> <file.c> --insn` prints a
   side-by-side retail|compiled objdump diff (branch targets function-relative) and the
   instruction-diff count; `tools/decomp/insn_diff.py` is the same as a library/CLI.
2. ~~Sibling finder~~ **done**: `python3 tools/decomp/find_siblings.py <fn> [-n 5]` ranks
   matched functions by normalised-asm similarity (cached in `build/sibling_cache.json`;
   first run ~35 s, then <1 s). A shape score >= 0.85 means "copy it and edit the spots".
3. **Fast permuter scaffold**: a script that emits a cut-down standalone `.c` (no
   `__attribute__((packed))`, which the permuter can't parse) plus a `compile.sh` passing only
   the needed `--defsym`s (~0.03–0.2 s per compile vs 2–4.6 s for the stock script).
4. **Priority dump wrapper** around `tools/decomp/agbcc-debug/pri.py` so "who wins the
   register" questions are one command.
5. **Symptom-indexed lever table**: `agbcc-matching-tricks.md` is a 1 000-line append-only log.
   Cheaper models need a short lookup table keyed by what the diff looks like.

## Lever table, indexed by diff symptom

| Symptom in the instruction diff | Try |
|---|---|
| Whole thing wrong shape / size | Clean rewrite from asm; copy a matched sibling; try `old_agbcc` |
| Wrong literal (folded `base+off` constant) | Data symbol instead of literal; two-statement pointer (`p = base; p += off;`); reach the object via its parent overlay |
| Record address added in wrong order | Repeat the full `bank[..].rec[..]` expression at each use instead of a `rec` local |
| Extra `lsl/lsr #16/#24` | Fix local/param type to the load width; cast a narrow-return callee through `((s32 (*)(...))f)` |
| Missing narrowing / wrong `asrs` vs `lsrs` | Signed vs unsigned param/local; `(u16)` cast on the argument |
| Two registers swapped (same size) | Separate locals for separate values; reuse one local across blocks; `u8` single-bit temps; redundant mask or duplicated case body to shift global-alloc priority (`pri.py`) |
| Constant hoisted out of a loop where retail reloads it | Load inside the loop; twice-assigned temp; fresh block-local pointer per use |
| Loop counter split / extra copies (PRE) | Share the counter variable with a later loop; set `i = 0` before other setup |
| Loop rotated / duplicated exit test | `if (!cond) { body } else break;` |
| Branch polarity / return block in wrong place | Ternary in the condition; `r` local + `return r`; `else { return 0; }`; case ordering |
| Two copies of a tail where retail has one | Write the tail out in every case; cross-jumping merges it |
| `bitfield` read is `ldr` where retail has `ldrb` | Byte overlay instead of a `:3` field |
| Final `lsr` hoisted out of a loop | u16 bitfield straddling a halfword (`__attribute__((packed))`) |
| Unrotated loop in SDK/library code | `/* match-flags: -O1 */` |
| Call via `_call_via_r3` | Function-pointer call — never call `_080F23DC` directly |

See `agbcc-matching-tricks.md` for the per-function detail behind each row.

## Sibling survey of the queue (2026-11-22)

`find_siblings.py` over the 162 queued drafts: 5 have a shape score >= 0.85 and 10 >= 0.70 —
the best first targets for a Haiku/Sonnet sibling-copy pass:

| Draft | Bytes | Sibling | Score |
|---|---|---|---|
| sub_0807F6D0 | 438 | sub_0807CCE0 (DrawUnk097ED434Piece) | 1.00 |
| sub_0807AD7C | 438 | sub_0807CCE0 | 1.00 |
| sub_080DA438 | 228 | sub_080DC594 (DrawBgTilemapRecords) | 0.93 |
| sub_080DF5F0 | 270 | sub_080DF228 | 0.89 |
| sub_0807C78C | 684 | sub_0807EEC4 | 0.89 |
| sub_0801045C | 276 | sub_080117A0 | 0.77 |
| sub_080819E0 | 860 | sub_0807EEC4 | 0.74 |
| sub_080B0EB4 | 256 | sub_080ADABC (AppendOamPanelFrame) | 0.73 |
| sub_080B3788 | 84 | sub_080B37DC | 0.72 |
| sub_080026DC | 532 | sub_080028F0 | 0.71 |

## Haiku trial results (2026-11-22)

Five Haiku agents, one per top sibling-survey draft, each told: run `find_siblings.py`, copy the
sibling, edit the differing spots, verify with `match_function.py --insn`, stop when stuck.

| Draft | Sibling score | Result | Tool calls | Time | Tokens |
|---|---|---|---|---|---|
| sub_0807AD7C | 1.00 | **MATCH** 438/438 | 3 | 14 s | ~75k |
| sub_0807F6D0 | 1.00 | **MATCH** 438/438 | 4 | 22 s | ~78k |
| sub_080DF5F0 | 0.89 | **MATCH** 270/270 | 9 | 50 s | ~86k |
| sub_080DA438 | 0.93 | no match, 107/228 | 13 | 107 s | ~101k |
| sub_0807C78C | 0.89 | no match, 339 → **546/684** (parked) | 23 | 277 s | ~149k |

Compare Opus: 100–330k tokens per run, sibling-copy wins in 35–50 s, hard cases 30+ min.

Takeaways:
- Shape >= 0.89 with the **same size** is a reliable Haiku win; it is a pure edit task.
- sub_080DA438 scored 0.93 but its sibling is a different size (structure differs: extra 5th
  arg, base kept in a stack slot). A high shape score with a size mismatch does not mean
  "copy it". Haiku correctly gave up within budget, which is the behaviour we want.
- sub_0807C78C (684 bytes, same size as sibling) did not match but Haiku lifted it from 49.6% to
  79.8% with a correct structure; the remaining diff is register allocation (a Sonnet/permuter job).
- Haiku follows the bounded-budget instruction well and does not burn tokens on sweeps.

## Round 2: Haiku first, Sonnet on what Haiku could not solve (2026-11-22)

| Function | Haiku | Sonnet | Landed |
|---|---|---|---|
| sub_080DA438 | 107/228 | **MATCH** (10 calls, 55 s, ~94k) | yes |
| sub_080B0EB4 | 254/256 (16 calls, 80 s) | **MATCH** (14 calls, 265 s, ~89k) | yes |
| sub_0807C78C | 546/684 | 604/684 (size flag differs) | notes only |
| sub_080026DC | 260 → 436/532 same size (20 calls) | **MATCH** (15 calls, 89 s, ~94k) | yes |
| sub_080819E0 | 402 (no gain) | 512/860, hack-free | parked 512 |
| sub_0801045C | 148 (no gain) | 167/276 (const-3 CSE blocker) | parked 167 |
| sub_080B3788 | 65 (no gain) | 65 + 420 s permuter, no gain | notes only |

Takeaways:
- Sonnet converts what Haiku gets *structurally* right: both matches were clean rewrites in the
  sibling's style (DA438) or a 2-byte register swap (B0EB4), at under 100k tokens each.
- Sonnet's wins came from **structural** levers (where an expression is computed; statement order
  plus consumer swap), not from sweeps. Brief Sonnet with "do not repeat Haiku's sweeps".
- Constant-CSE and fold/combine blockers (0801045C: a shared `3` pseudo in ip; B3788: two shifts of one value merged before register allocation) are
  beyond both tiers and the permuter: escalate to Opus or park.

## Next iteration: one recipe for every tier (2026-11-22)
Round 3 (Haiku → Sonnet → Opus over ~40 functions) matched 16. Almost every Sonnet and Opus win was
one of about 20 named levers, applied after a diagnosis that is now a tool. Both are packaged so a
Haiku agent can run the Opus procedure:
- `docs/lessons/haiku-opus-recipe.md`: semantic checklist → three views → symptom category A–H
  → ordered rewrites → stop rule and report format.
- `tools/decomp/regalloc_report.py <fn> <file.c>`: the global-alloc order with priority, hard reg
  and the C source lines of each pseudo (the RTL/pri.py step Opus did by hand).
Also: rank candidates by instruction-diff count, not bytes. Seven queued drafts scored high only
because they were semantically wrong.

### Recipe trial 1 (2026-11-22): Haiku + haiku-opus-recipe.md on sub_080E219C
Haiku cut the diff from 60 to 22 instructions in 13 tool calls and about 109k tokens. It got every
register right by reading `regalloc_report.py` (src pri 18604 vs dst 19758), then applying levers E2
(split a counter) and E9 (do-while to add refs) to flip the order. Sonnet, without the tool, spent 29
calls on decl-order and type sweeps and did not move it. The remaining diffs are scheduling only.
