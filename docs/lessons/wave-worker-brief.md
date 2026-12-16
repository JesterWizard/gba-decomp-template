
> **Historical.** This brief targets an old wave container and is superseded by
> [worker-playbook.md](worker-playbook.md). In particular: write in your assignment's
> output directory (not `src/decompiled/`), the 5-function assignment is obsolete, and
> bounded vs long-form mode is set by the assignment. The levers below are still useful.

# Wave worker brief — matching decompilation (Yu-Gi-Oh! GX Duel Academy, GBA)

You are one worker in a wave. You own **exactly the 5 functions listed in your job file**
(`/home/node/wave-work/wave-<N>/w<K>.md`). Ignore every other function in the repo.

Repo: `<this-repo>` (already on the wave branch). The orchestrator integrates
your results; you never touch git.

## Hard rules — read before anything else

1. The **only** files you may create or edit are your candidate C and notes inside the
   output directory named by your assignment (current assignments use
   `build/<run>/<fn>/`; the old wave container used `src/decompiled/<fn>.c`). Never edit
   `src/matched/`, `src/decompiled/` (unless that is your assignment dir), `include/`,
   `asm/`, `analysis/`, `docs/`, `data/`, `Makefile`, any other function's files, or any
   shared tool.
2. Never run `make`, `git`, `park_wip.py`, `integrate_c.py`, `permuter/auto.py`, or anything that
   rewrites repo state. `make`/`make compare` cannot run in this container (no `baserom.gba`);
   function-level verification goes through `match_function.py`, which is enough.
3. Do not pass `--record` to `match_function.py` (it writes a shared scores file).
4. If your candidate needs a struct/typedef, declare it **locally in your `<fn>.c`** (and a matching
   `extern` for globals). Do not add it to `include/unknown-types.h`.
5. Do not use hacks: no `register`, no `asm volatile`, no offset-casts
   (`*(u16 *)((u8 *)p + off)`), no register-named locals (`r3`, `r5`), no `goto` labels copied from
   the listing, no `_080F2xxx` libgcc thunks, no `#define`-renamed functions. This is **semantic
   C**: real structs, arrays, loops, switches, enums.
6. C89/gnu89 (agbcc). Declarations at block start. `//` line comments are fine.

## Where these functions are

All remaining functions are **opcode stubs**: `src/matched/<fn>.c` is a bare
`asm(".byte …")` blob and `asm/matchings/<fn>.s` is the byte dump that the ROM peel builds
from. There is no readable asm in the tree, so disassemble instead:

```bash
python3 tools/decomp/disasm_fn.py <fn>              # full listing, pool words + call targets annotated
python3 tools/decomp/disasm_fn.py <fn> -n 80        # first 80 instructions
python3 tools/decomp/agent_packet.py <fn>           # packet: struct fields, callees, m2c seed (often sparse)
python3 tools/decomp/find_siblings.py <fn> -n 3     # already-matched functions with similar shape
```

Read the **whole** function before writing anything (a 1 KB function is ~500 instructions; read
it in slices of ~120). The literal-pool words are shown as `; = 0x…`; ROM addresses
`0x08……` that name a function are followed by its symbol.

Already matched C for the same subsystem is the best reference: `src/matched/*.c` (grouped files
such as `src/battle.c`, `src/menu.c`; `python3 tools/decomp/groups.py where <sym>`). Reuse the
idioms and struct types you find there rather than inventing new ones.

## Verification

```bash
python3 tools/decomp/match_function.py <fn> src/decompiled/<fn>.c --insn
```

- `MATCH` (exit 0) → done. Leave the file exactly as verified; do not reformat afterwards.
- `DIFF` → it prints the byte score and an instruction-level retail|compiled diff. Work the diff:
  - `python3 tools/decomp/regalloc_report.py <fn> src/decompiled/<fn>.c` when registers differ
  - `docs/lessons/haiku-opus-recipe.md` has a symptom→lever table (categories A–H) and the stop rule
  - **Do NOT read `agbcc-matching-tricks.md` whole — it is 149 KB.** Search the generated
    index instead, then read only the bullets it points at:
    ```bash
    python3 tools/decomp/tricks_index.py --search "ands.*dest" --full   # symptom -> idiom
    ```
- **Know which class of diff you have before you start.** `python3 tools/decomp/triage_diff.py <fn>`
  reports `REG_ONLY` (identical instructions, only registers differ — an allocator-priority job:
  use `regalloc_report.py`, do NOT rewrite logic), `SAME_SIZE` (tuning), or `SIZE` (different
  length — usually needs a fresh draft copied from a matched sibling, not tuning).

- **Try `old_agbcc` early**: put `/* match-compiler: old_agbcc */` as the first line of the file.
  Most final files in this repo use it. If a match only works with it, keep it.
- `/* match-flags: -O1 */` / `-fprologue-bugfix` exist for library-like leaves; use only if the
  shape clearly needs it.

## Levers that decided matches in wave 1 (try these before the brute force)

In wave 1 these turned near-misses into matches, over and over. Reach for them early.

1. **Symbol-first nested access.** Write
   `gData_02022250.bank[code >> 7].rec[code & 0x7F]`, never an offset sum or a cast through
   `u8 *`. This is what reproduces retail's literal-pool order and base-before-stride
   evaluation, and it flipped several functions from 100+ diffs to MATCH.
2. **The list-count comma idiom** (from `src/matched/sub_0803675C.c`):
   ```c
   i < (s32)((p = gData_02022250.bank, side = a->byte.unk0_0, bit = p[side].hdr.unk1B_7),
             (((0x3F & p[side].hdr.unk1C.unk1C) << 1) | bit))
   ```
   Forces base→`ip`, stride→`r5` the way retail has them. Several wave-1 matches needed it.
3. **Struct size trap:** a `union { u16 h; struct {...} f; }` is **4 bytes** in agbcc (it pads
   to word), which shifts every field after it. Use plain bitfields on one `u16`
   (`u16 lo:2; u16 cnt:8; u16 hi:6;`) when the record layout must stay tight — this alone fixed
   two functions from 13 diffs to MATCH.
4. **Counter bumps need two reads:** `n = cnt; n++; cnt = n;` inside the case, with a
   block-scoped `u32 n` per case. `cnt = cnt + 1` produces the wrong shape.
5. **Callee declared `u16` but retail has no zero-extension** after the `bl`: call through a
   word-returning pointer, don't redeclare the function:
   ```c
   typedef u32 (*Fn080317E4)(union UnkArg_08039FF4 *a, u32 b);
   if (((Fn080317E4)sub_080317E4)(a, b) == 0)
   ```
   A local `extern` with a conflicting type breaks group packing at integration time.
6. **Branch shape sets the tail layout.** `if (x) return 1; return 0;` (not `return x;`) and
   keeping two separate `return 0`s so jump.c shares one `movs r0,#0` block. Conversely,
   forcing *every* failure path to `break` into one shared fail block is what lets agbcc
   cross-jump nine tails in a large function.
7. **Switch case *order* is the compare-tree:** put the case groups in the order retail's
   compares appear (often not address order). One function went 221 → 0 diffs on order alone.
8. **Loop-invariant hoisting:** if the record field is read straight from
   `gData_08F243CC[i]` inside the loop, loop.c hoists the base; read it into a `u16 id;` local
   first. The reverse trick (duplicating the bound with `i = 0; if (i < c) do {...} while
   (i < c);`) is needed when retail *does* reload the bound every iteration.
9. **Type width picks the register:** the same value as `u32` vs `u8` changes whether the
   allocator splits the pseudo and spills a live pointer. If a pointer falls out of `sl`,
   widen the small field first, don't restructure.
10. **Gate constants into a local** with `== (m = 0x18F9)` when retail keeps the literal in a
    register instead of loading it from the pool each iteration.

Cross-check tip that found real bugs: compare **per-callee `bl` counts** against retail. A
byte score can hide a duplicated call site; the counts cannot.

## Wave 2 additions

- **Jump tables are scored correctly now.** `match_function.py` resolves `R_ARM_ABS32` entries
  that point at the `.text` section symbol, so a switch table's words are compared against
  retail instead of counting as diffs. If a table still scores DIFF, it is the code, not the
  harness.
- **Bit extraction width picks the sequence.** `(u16)x & 0x80) >> 7` → `lsls #16; lsrs #23`;
  a `s32` local → `ands #0x80; asrs #7`; `u8` folds it away entirely. Keep the local the same
  width as retail's value.
- **Switch case order is emission order, often descending** (0x80, 0x7F, 0x7E…). Reordering
  case groups has moved functions from ~100 diffs to near zero more than once.
- **Per-case `return X;` is not always wrong.** When retail shows several `movs r0,#X` blocks,
  keep separate returns; when it shares one, force a single trailing `break`/return.
- **Mask constants come from bitfield stores.** `movs #4; negs` or `movs #0x10; negs` need
  `p->unk20_0 = 0`-style bitfield writes; byte `&=`/`|=` collapse to shorter constants.
- **`u32 id` locals are load-bearing** for `(u16)` narrowing (`lsls #16`) and signed compares;
  widening/narrowing one local can flip a whole function.

## Budget and stop rule (historical bounded mode only)

In the old bounded wave: at most **~30 compiles** and **~20 minutes** per function.
Long-form workers have no wall-clock cap and follow
[worker-playbook.md](worker-playbook.md); they stop only at MATCH or proven exhaustion.

Then leave the best candidate in the assignment output directory (old waves used
`src/decompiled/<fn>.c`) and note the blocker in the `.md`. A good
70–90% draft with correct structure and accurate notes is a **success** for this wave; the
orchestrator parks it for a later, better-informed attempt. Do not fake semantics to chase bytes,
and do not keep a semantically wrong file because it scores higher.

Round out each function in this order: (1) clean rewrite from the listing, (2) copy a matched
sibling's idioms, (3) `old_agbcc`, (4) the lever table for the exact diff symptom, (5) stop.

## Notes file format (`src/decompiled/<fn>.md`)

```markdown
# <fn>

- **Status:** MATCH | DIFF
- **Score:** N/M bytes, K instruction diffs
- **Compiler:** agbcc | old_agbcc
- **Role:** one sentence on what the function does

## Tried
- the main moves you made (2–6 bullets)

## Blocker / next
- the exact remaining diff (category letter from the recipe table) and the next lever to try
```

## Report back to the orchestrator

Your final message must be **only** this table (no code, no logs):

```
fn | MATCH | bytes | compiler
fn | DIFF | N/M | K insn | one-line blocker
```

plus at most 5 lines of notable findings (e.g. "sub_X and sub_Y are the same routine with a
different table"). That is all the orchestrator reads.
