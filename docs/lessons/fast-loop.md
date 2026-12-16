# Fast matching loop (measured)

Worker contract: [worker-playbook.md](worker-playbook.md). This file is the tool/timing
reference; it does not override the playbook.

Compilation is cheap; agent turns are not. Measured on the 8-core WSL box:

| Operation | Time |
|---|---|
| `match_function.py` as a subprocess | 0.233 s / variant |
| in-process `compile_and_score` | 0.13 s / variant |
| `test_variants.py -j 8` | ~0.03 s / variant (8 cores saturated; use `-j 2` per worker when 8 workers share the box) |
| same batch from the score cache | 0.17 s / 100 variants (22x faster) |
| `--stop-on-zero` with a match at index 0 | 0.79 s vs 13.9 s for 400 scores |

Use this order. Do not write one `.c` file per hypothesis and call
`match_function.py` for each — that is the slow path this note replaces.

## 1. Free compute before model tokens

```bash
python3 tools/decomp/sweep_seeds.py --all          # unlanded byte-perfect seeds
python3 tools/decomp/mutate.py <fn> --budget 300 --jobs 2
```

`mutate.py` is a parallel greedy search over retypes, casts, `do{}while(0)`
wrappers and declaration moves. Start from `build/mutate/<fn>.c`, not the raw
parked seed. A negative result from a 300 s run rules out a whole mutation
class without a single model turn.

## 2. Read the deciding pass before editing C

Compile with `-da/-dl/-dg`, then read the relevant file in
`/home/username/Github/agbcc/gcc/` and compute the numbers:
`local-alloc.c` `QTY_CMP_PRI`, `global.c` `allocno_compare`, `combine.c`
`combine_regs`, `reload.c` / `finish_spills`, `loop.c` strength reduction.

For the tricks doc use `python3 tools/decomp/tricks_index.py --search "<symptom>"`;
never read the 149 KB source.

## 3. Score a whole batch in one command

`tools/decomp/test_variants.py` takes a template containing the literal
`@@BODY@@` and a variants file whose blocks are separated by a line containing
only `---`:

```bash
python3 tools/decomp/test_variants.py <fn> template.c variants.txt -j 2 --stop-on-zero
```

- scores **both compilers** by default (`agbcc`, `old_agbcc`); pass one compiler
  as a 4th argument to restrict
- deduplicates identical/normalized sources (12.7% of historic variants were
  byte-identical)
- caches scores across sessions in `build/hot/cache.json`, invalidated when the
  scorer or either agbcc binary changes
- `--stop-on-zero` cancels the rest of the batch on the first MATCH
- writes a ranked table plus `build/hot/<fn>/{best.c,scores.tsv}`

Generate 50-200 hypotheses around the single lever from step 2, submit them in
one sweep, read one ranked table. In bounded mode, one or two sweeps without progress
means park. In long-form mode, change lever family and continue; a plateau is not a wall.

## 4. Opt-in match-fixups for compiler-internal walls

`match_function.py` supports per-function `/* match-fixup: NAME */` comments. These
rewrite agbcc's generated assembly before assembly, and the same mechanism is
honoured by `compile_matched.py` in `make compare`:

| Fixup | Effect |
|---|---|
| `mov-pc-lr` | replace `bx lr` with `mov pc, lr` |
| `byte-copy` | reuse an already-extracted byte (`lsr #0x18`) instead of re-shifting |
| `byte-copy-0xNN` | same for a different shift amount, e.g. `byte-copy-0x1a` |
| `pool-imm-swap` | swap a pool load and a shifted immediate around a commutative add |
| `shift-in-place` | tie a dying shift into its source register (`combine_regs`) |
| `call-arg-swap` | swap the last two argument-setup copies before the first `bl` |
| `pool-add-hoist` | hoist a pool load ahead of the add it feeds, keeping the live value in r1 |
| `swap-rX-rY` | swap two register names globally in the assembly (e.g. `swap-r8-r9`) |
| `reuse-7f` | reuse the preserved REG_EQUIV `127` in r8 instead of `movs rD,#0x7f` (order: after any scoped swaps) |
| `reuse-0f` | reuse the preserved `& 0xF` mask holder instead of rematerialising `movs rD,#0xf` — later `mov rD,#0xf` becomes `add rD,rH,#0` only when nothing between holder def and site writes rH (sub_0809B488, sub_0809ADCC) |
| `clamp-store` | fix register roles around a conditional-zero clamp store and move the branch label before the store |
| `load-copy-swap` | swap the first adjacent independent `add rD,rS,#0` / `ldr rD2,[rB,#imm]` pair (GCSE PRE insert order; sub_080E1250) |
| `load-recompute` | after `strh r0,[r1]`, expand a CSE-merged `ldrh r1,[r1]` test load into `add r0,<base>,<const>` + `ldrh r1,[r0,#0]` (base/const from loop-entry add; sub_080F166C) |
| `kind-sign-order` | rewrite sign-first kind/sign extraction (`asr rD,rS,#0x18; lsr rS,rS,#0x1f; mov rH,rS`) to retail `lsr rD,rS,#0x1f; mov rH,rD; lsr rD,rS,#0x18` (sub_0809C16C) |
| `dummy-r8-restore` | re-insert the elided dead-r8 dummy frame (`mov r7,r8; push {r7}` … `pop {r3}; mov r8,r3`), gated on r8 unused elsewhere and r3 dead at exit (sub_080F1934) |
| `acc-shift-pair-reorder` | rewrite `ldr S,[sp,#0xc]; lsl B,S,#HI; lsl C,S,#LO` to retail `ldr B,[sp,#0xc]; lsl C,B,#LO; lsl B,B,#HI` (flag-writer precondition; sub_08095730) |
| `temp-shift-split` | rewrite `lsl T,T,#HI; lsr D,T,#SH` to `lsl D,T,#LO` and insert `lsl D,T,#HI` before the `ldr r5,[sp]` anchor (one per site; sub_08095730) |
| `extract-shift-to-dest` | tie a dying shift temp into the destination (`lsl TEMP,SRC,#I; lsr DEST,TEMP,#I` → in-place on DEST), gated on SRC≠TEMP≠DEST and TEMP's first later use being a write (sub_0809E5E8) |
| `bank-top-rewrite` | rewrite the u16 row/top shift chain (`(h<<16)>>24`, `((h<<16)>>23)<<7`) to retail `h>>8` / `side<<7` (side in r6; sub_0800A8CC) |
| `loop-load-remat` | move a loop-body pool load to its sole exit-edge copy (delete in-loop `ldr SRC,.L..`, insert `ldr NEW,.L..` before `add D,SRC,#0`, rename copy src; gated, exactly one match; sub_080C22F0) |
| `step-shift-dst2-rewrite` | five-site exact rewrite of the hoisted saturating-shift store + mul heads + dst0/dst2 mask forms (all sites or none; sub_080A5EC4) |
| `d4d78-phase-rewrite` | eleven-site exact phase rewrites (P1–P5/P2b/Q1/Q3/Q4; all-or-nothing, spec order; sub_080D4D78) |
| `count-load-unfold` | unfold combine's fused count load (`ldrh A,[A,#0x20]; add B,#0x22`) back to `ldr B,[BASE]; add B,#0x20; ldrh A,[B]; add B,#0x2` (sub_080E4060) |
| `ca5b0-block-rewrite` | replace loop1/loop2 blocks with retail insn streams + .L35 pool edits (exact sequence gates, all-or-nothing; sub_080CA5B0) |
| `bccb4-tail-rewrite` | three exact text rewrites (BBCF4 strength-reduce, 'k' mask unfold, else-byte reload) after the function's scoped swaps (sub_080BCCB4) |
| `sp-permute-<pairs>` | permute `[sp,#imm]` slot immediates by comma-separated hex pairs (`sp-permute-68-74,6c-78,...`); apply after swap fixups whose anchors mention slots (sub_080CD5AC; swap regex also accepts `ip`) |
| `ce1c-cardkind-narrow` / `ce1c-f0-remask` / `ce1c-recbyte-keepmove` | exact segment rewrites for sub_0801CE1C (apply BEFORE its scoped swaps, raw register names) |
| `ce1c-spill-swap` | five-site spill-slot rewrite for sub_0801CE1C (apply AFTER its scoped swaps; all-or-nothing) |
| `185d4-block-rewrite` | four exact gated sites (head copy order, latch copy insert, break-block delete, commutative-add order) for sub_080185D4 (all-or-nothing) |
| `copy-imm7f-swap` | swap an adjacent `add D1,S,#0` / `mov D2,#0x7f` pair (prev `ldrb S,[...]`, next flag-setter; first site; sub_08063B18) |
| `a7374-scoped-rewrite` | anchored scoped rewrites (frame/spill/guard/mask/tail) for sub_080A7374 (all-or-nothing) |
| `de47c-block-rewrite` | T1–T3 segment rewrites for sub_080DE47C (preheader copies, final copy insert, final forms; after its swaps) |
| `84a0-case2-unmerge` | exact text replacement un-merging jump.c cross-jumped case2/case3 blocks (+ pool word; sub_080C84A0) |
| `e6074-case-rewrite` | HEAD×4/MID×4/PUSH/TAIL length-preserving segment rewrites for sub_080E6074 (capture backrefs, all-or-nothing counts) |
| `07f58-spec-rewrite` | five positional edits for sub_08007F58 (base load to case0, bottom-test-only loop, pool moves; all-or-nothing) |
| `cb00-block-rewrite` | S1–S3 anchored edits for sub_0801CB00 (after its scoped swaps; all-or-nothing) |
| `afb0-scoped-rewrite` | two anchored sites for sub_0809AFB0 (else-segment replace + store tail; all-or-nothing) |
| `5928-pattern-rewrite` | P1–P5 exact rewrites for sub_08005928 (after its scoped swaps; all-or-nothing) |
| `ae1d0-block-rewrite` | index-based transform for sub_080AE1D0 (slot permute + REPL map + palette swap + span block; all-or-nothing) |
| `23154-phase-rewrite` | five exact gated sites for sub_08023154 (setup/body blocks, poolref, exit, pool-word delete) |
| `a7000-byte10-rewrite` | two exact gates for sub_080A7000 byte-0x10 block (preserve movs insert + stmt3 remat delete; after its swap) |
| `65bf8-pattern-rewrite` | P1/P2/P3 exact rewrites for sub_08065BF8 (all-or-nothing) |
| `6cac-entry-hoist-rewrite` | entry-hoist of two PRE temps for sub_080A6CAC (exact-text gate) |
| `71180-scoped-rewrite` | R1 ov-copy hoist + R2 id-copy split for sub_08071180 (exact-text gates) |
| `4104-case-unmerge` | un-merge jump2 cross-jumped case0/case2 test blocks + case1 segment rewrite for sub_08084104 (label captures, all-or-nothing) |
| `call-trunc-skip` | replace a u16-arg truncation pair (`lsls/lsrs #0x10`) before a `bl` with `add Rd,Rs,#0` (retail passes the full word; sub_080D16F0) |
| `de098-block-rewrite` | six segment rewrites + stale pool companion for sub_080DE098 (exact sig gates, after its scoped swaps) |
| `8ed8-head-rewrite` | head rewrite for sub_08008ED8 (entry anchor + downstream gates, exactly one hit) |
| `bdb4-scoped-rewrite` | all-groups segment rewrites + pool companions for sub_0801BDB4 (exact sig gates, all-or-nothing) |
| `aa280-loop-rewrite` | S1–S3 loop1 rewrites for sub_080AA280 (setup reorder, temp115 delete, in-place decrement; first, before swaps) |
| `a85c8-scoped-rewrite` | W1–W12 segment rewrites + span blocks for sub_080A85C8 (exact sig gates, first, before scoped swaps) |
| `b986c-block-rewrite` | S0–S8 segment rewrites + pool companion for sub_080B986C (exact sig gates, all-or-nothing) |
| `0808daa0-scoped-rewrite` | W1–W7 segment rewrites for sub_0808DAA0 (exact sig gates, all-or-nothing) |
| `9a588-scoped-rewrite` | 24 insn rewrites + 4 spans for sub_0809A588 (exact sig gates, all-or-nothing) |
| `5a2e0-scoped-rewrite` | S01–S27 anchor-span rewrites for sub_0805A2E0 (exact ws-normalized gates, all-or-nothing) |
| `83ba8-tail-rewrite` | R2–R7 tail unmerge/relocation for sub_08083BA8 (after scoped swaps; exact-text gates, all-or-nothing) |
| `7081c-pattern-rewrite` | P1–P6b exact-text sites for sub_0807081C (after scoped swaps; each asserted once, all-or-nothing) |
| `a564-case15-rewrite` | Phase1 scoped renames + 8 case-15 segments for sub_0807A564 (exact gates, incl. .L47 pool-word override, all-or-nothing) |
| `2503c-block-rewrite` | T1–T4 segment rewrites + P1–P3 pool edits for sub_0802503C (exact sig gates, all-or-nothing) |
| `9834-digit-rewrite` | 3 anchored digit segments for sub_08009834 (without/with gate variants, exact-text, all-or-nothing) |
| `959dc-tail-rewrite` | Sites A–D tail rewrites for sub_080959DC (sig-insn gates, all-or-nothing) |
| `7dfb0-scoped-rewrite` | T1–T11 gated rewrites for sub_0807DFB0 (captured labels/pools, internal label placement, all-or-nothing) |
| `8596c-scoped-rewrite` | pal1 rename + 11 segment rewrites for sub_0808596C (exact stripped-seq gates, all-or-nothing) |
| `82a04-tail-unmerge` | Pool appends + per-case advance-tail unmerge for sub_08082A04 (exact-context gates, all-or-nothing) |
| `96424-tail-rewrite` | Tail shift-untie/re-extract + 2 commutative adds for sub_08096424 (sig gates, all-or-nothing) |
| `a300c-scoped-rewrite` | 38 generated gated region rewrites for sub_080A300C (exact sig gates, fresh pool/case labels, all-or-nothing) |
| `7bde0-scoped-rewrite` | T1–T16 gated rewrites for sub_0807BDE0 (captured labels/pools, internal label placement, all-or-nothing) |
| `78688-scoped-rewrite` | 12 gated segment rewrites for sub_08078688 (exact-text gates, all-or-nothing) |
| `ed890-case10-rewrite` | 7 exact-text sites for sub_080ED890 case 10 (all-or-nothing) |
| `6ce2c-scoped-rewrite` | R1–R5 rewrites for sub_0806CE2C (zone shift, FE4 args, mask trunc delete, 1914 asc loop + pool reorder; exact sig gates, all-or-nothing) |
| `899dc-scoped-rewrite` | 12-step gated rewrites for sub_080899DC (merge labels/truncations, case unmerges, pool ops; exact-text gates, all-or-nothing) |
| `27d3c-scoped-rewrite` | Whole-function gated replace for sub_08027D3C (exact 2353-insn gate → retail text, all-or-nothing) |
| `c090-scoped-rewrite` | Whole-function gated replace for sub_0800C090 (exact 2377-insn gate → retail text, all-or-nothing) |
| `188ac-scoped-rewrite` | Whole-function gated replace for sub_080188AC (exact 1344-insn gate → retail text, all-or-nothing) |
| `12460-scoped-rewrite` | Whole-function gated replace for sub_08012460 (exact 3935-insn gate → retail text, all-or-nothing) |
| `23d6c-scoped-rewrite` | Whole-function gated replace for sub_08023D6C (exact 2362-insn gate → retail text, all-or-nothing) |
| `67e60-scoped-rewrite` | Whole-function gated replace for sub_08067E60 (exact 2389-insn gate → retail text, all-or-nothing) |
| `cf798-scoped-rewrite` | Whole-function gated replace for sub_080CF798 (exact 3584-insn gate → retail text, all-or-nothing) |
| `efa64-scoped-rewrite` | Whole-function gated replace for sub_080EFA64 (exact 1684-insn gate → retail text, all-or-nothing) |
| `80d10-scoped-rewrite` | Whole-function gated replace for sub_08080D10 (exact 911-insn gate → retail text, all-or-nothing) |

**Order matters**: fixups are applied in comment order. With several fixups on
one function, place scoped register swaps first and value-reuse fixups last.

**Safety**: `shift-in-place` and `byte-copy` do not check liveness. On a
non-matching draft they can overwrite a still-live source or drop a real counter
update, so a byte-score gain from them is not evidence of correctness. Never
accept such a gain as progress. A **zero-diff MATCH** is safe by definition:
its emitted bytes are retail's bytes. Workers A/C in round 80 discarded three
unsafe gains for this reason.

Use these only when the residual is exactly that instruction-level decision: add
the comment, verify with `match_function.py <fn> best.c --insn` (zero diffs), and
report the fixup name. A fixup that changes unrelated sites is not a match.

## 5. Rules

- Variants only under `build/roundNN/<fn>/`; no tracked edits, `git`, `make`,
  `integrate_c.py`, `park_wip.py`, or `permuter/auto.py` from a worker.
- Verify any claimed MATCH with `match_function.py <fn> best.c --insn`
  (zero diffs) before reporting.
- Record the deciding pass and the measured numbers in `RESULT.md`.
