
> **Reference, not a stop rule.** The symptom/lever table is current; the "30 compiles"
> stop in Step 3 applies to bounded packets only. Long-form workers continue per
> [worker-playbook.md](worker-playbook.md) until MATCH or proven exhaustion.

# Haiku recipe: Opus-level matching as a fixed procedure

Opus wins on hard functions came from a handful of repeatable diagnoses, not from
open-ended reasoning. This file turns each into a mechanical step: run a tool, look up
the symptom, apply the listed rewrites in order, keep what lowers the instruction-diff
count. Distilled from the Nov 2026 tiered loop: 16 Sonnet/Opus matches, about 60
Haiku/Sonnet/Opus reports.

## Rules that apply to every step

1. **Score by instruction diffs, not bytes.** `match_function.py <fn> <file> --insn`
   prints `instruction diffs: N`. One early register swap can make the byte score
   collapse (109/326 with 40 insn diffs beat 224/326 with 51). Keep a change if it
   lowers N, or if N stays the same and the size gets closer.
2. **One change per compile.** Write `vN.c`, score it, keep the best file as `best.c`.
3. **Never keep a semantic change to gain bytes.** Seven queued drafts this round scored
   high *because* they were wrong (see step 0).
4. Allowed last-resort lever: `do { stmt } while (0);` around a statement. It raises
   the refs weight of pseudos used inside it and resets cse. Mark it `/* load-bearing */`.

## Step 0: semantic check (do this first, always)

Walk the asm once against the draft and check each of these. Each one was a real bug
this round:

| Check | Bug seen |
|---|---|
| Every local's width vs the asm (ldrh/ldrb/ldrsh, lsl/lsr #16/#24 after ops) | `u8 dy` truncating a signed delta (sub_080EBB70); `u16 x` dropping a position half (sub_080ADC6C); `u8 key` vs u16 table (sub_0806E22C); `s8 idx` for a 14-bit field (sub_08003CFC) |
| Signed vs unsigned compare (bgt/ble = signed, bhi/bls = unsigned) and divide (`_080F240C` signed, `_080F2574` unsigned) | sub_080ADC6C, sub_080B9E4C, sub_080BACC0 (`(u16)(x - 1) <= K`) |
| Operand order and direction of every compare | sub_080945B8 (`x <= unk0A*32 + 0xF0`, the draft had it inverted) |
| Which struct instance is written (base register in the store) | `slots[0]` instead of the current slot (sub_080B7C4C) |
| Statements that are conditional in the asm (behind a branch) | `flag = 1` set unconditionally (sub_0805A5EC) |
| Calls the asm never reaches, and call order | sub_0806E094, sub_080BACC0 |
| Hacks: `#define fn fn_hdr`, direct `_080F2xxx` calls, `__typeof__` | use the header prototype and narrow params inside; use `/` and `%` |

Fix every bug, then start from the corrected file even if it scores lower.

## Step 1: get the two views

```bash
python3 tools/decomp/match_function.py <fn> best.c --insn            # what differs
python3 tools/decomp/regalloc_report.py <fn> best.c                  # why (register order)
python3 tools/decomp/find_siblings.py <fn> -n 3                      # who to copy
```

`regalloc_report.py` lists every globally allocated pseudo in allocation order, with its
priority, hard register, and the C lines that use it. Higher `pri` picks first; equal
`pri` goes to the lower pseudo number. `pri = floor(log2(refs)) * refs / live_length`.

Read any matched sibling with shape >= 0.5 and copy its idioms for the same
globals and structs. This was decisive in sub_080B7C4C (the `(s64)` slot cast),
sub_08004078 (the OR form) and sub_080026DC.

## Step 2: classify each diff block and apply the rewrites in order

### A. Operand order swapped in `ands`/`orrs`/`adds` with a constant
1. If the other operand equals a known value in that branch (switch case, `== K`
   test), write the **literal constant** or a **bitfield** test/store instead of the
   variable. In sub_080A0164, cse substituted the register holding `a == 1`.
2. Use the variable on one use and a literal on the other (sub_080A0408).
3. Use a bitfield store (`p->bit = 1`) instead of `|= 1`/`&= ~1` (sub_080A0164,
   sub_080BACC0). The bitfield store gives `movs #2; negs; ands` (SImode -2).

### B. Retail recomputes a value in a branch, ours reuses the compare result
1. Compare through a narrower type: `u8 hi = w >> 24; if (hi >> 2 <= 3)`. cse cannot
   merge it with the later `w >> 26` (sub_080C6604).
2. Read the field again in the branch instead of using the local.
3. If retail shares a shift-left but recomputes the shift-right (`lsl rA,#k; lsr rB,rA,#s`
   in both places), read ONE side through a wider field with the same top bit and shift
   the difference: `lo:18 >> 6` instead of `count:12` (sub_080B3480).

### C. Retail reloads a constant or table address at each use, ours hoists it
1. Read the table **inside the loop condition/body**, not into a hoisted local
   (sub_0806E22C).
2. Wrap each use's statement in `do { } while (0)` to reset cse (sub_0801045C).
3. Use the constant from a local on one use and a literal on the next (sub_080A0408).

### D. Retail has an unfolded `ldr base; adds #K`, ours a folded literal
1. Access it as a **struct member** of a struct of arrays:
   `((const struct { s32 a[2]; s32 b[2]; } *)gData_X)->b[i]` (sub_0808B51C).
2. If retail loads the base **before** the index math, the base is a **symbol**: add
   `SET_ROM_DATA gData_X, 0x...` and `extern const T gData_X[];` instead of a literal
   cast (sub_080BE55C).
3. Two-statement pointer: `p = base; p += K;`.
4. An `adds rX,rBase,#K` emitted before adding the index means a BLKmode struct whose
   array element is 2-aligned: declare the field as `u16 e[N][2]` (a u16 row, not a
   struct of two u16), with a total size that is not 1, 2, 4 or 8 (sub_080B6048).

### E. A value sits in the wrong register (the most common case)
Run `regalloc_report.py`, find the two pseudos that should swap, and compute how their
`pri` must change. Then try:
1. **Remove a named local** that loop.c would create anyway (`next = dst + 0x20` →
   `dst += 0x20` after the loop). It changes the pseudo number, so it changes the
   tie-break (sub_080D4F88, `pri` tie 3076 vs 3076).
2. **Split one local into two** (a second text pointer `t2` for one block) to lower each
   half's refs (sub_0808B51C, x 8333 vs merged t 2142).
3. **Give a temp a single set**. Put the constant as the OR destination:
   `hi = f1 << 24; arg = 0x70000; arg |= hi; arg >>= 16;` instead of
   `(0x70000 | (f1 << 24)) >> 16`. regmove tied the IOR result to the dying temp and
   added a set (sub_08004078).
4. **Do the whole computation in each branch** instead of locals live across the join;
   jump2 cross-jumps the shared tail (sub_080BE55C).
5. Use a **ternary for a value spilled at a join**: `pal = d ? 4 : 7;` gives one store;
   `if` gives one per arm (sub_080BE55C).
6. Narrow call arguments through the sibling's cast,
   `((void (*)(u32, u16, u16))f)(...)`. That forces retail's `movs tmp; adds rN,tmp,#0`
   temp+copy (sub_0807C78C).
7. Shorten a live range: `(z << 16)` written at both uses instead of `z <<= 16` once
   (sub_0807C78C).
8. A function-wide base pointer that gets spilled: declare a fresh block-scoped
   `p = &gData_X;` in each block instead (sub_080B3480).
9. Raise a value's refs with `do { stmt } while (0)` around one use, or lower them by
   removing do-while wrappers that mutate.py added (sub_08004078: removing them dropped
   `k` below `mode`).
10. Remove wrappers and casts left by mutate.py first, then re-score. Several were
   compensating for a wrong type.

### E1. Every block-0 temp sits exactly one register lower (or higher) than retail
An argument register is live (or free) in retail but not in ours. Check that the
function's own parameter count is right: look at what every caller sets before the
`bl`. A parameter that is only passed through to a callee still blocks r1/r2 for
local-alloc. Use a 1-arg cast of the callee only if no caller sets the register
(sub_0801A8A4).

### E2. A loop is reversed / down-counted / strength-reduced where retail counts up
1. Build the loop-dependent argument in a multiply-assigned user variable:
   `t = j << 2; t += 0x320; t += row * 16;`. loop.c will not reduce it (sub_08097CBC).
2. Read a struct field directly in the call expression, not through a pointer local.
   A `q = &OV->f` pointer folds into a pool constant (sub_08097CBC).

### F. The load lands in the address's register; retail loads into the shift's register
Combine folded the memory read into the shift. Use a volatile read:
`w = *(vu16 *)src;` (sub_08090A28).

### G. Extra or missing `lsl/lsr #16/#24`, wrong `asrs`/`lsrs`
1. Fix the local/param width to match the load.
2. Counters are usually `s32`: retail has no narrowing after `i++`.
3. Call a narrow-return callee through a function-pointer cast.

### H. Block layout, branch polarity, shared tail
1. A range ladder becomes a `switch` with written-out `case` labels (no GNU ranges).
   This gives retail's layout and removes flag variables (sub_080253E4).
2. A value used in a shared tail after a switch: `u32 st; switch ((u8)st)` keeps it from
   folding to per-case constants (sub_080BACC0).
3. Write the tail out in each case, or merge it; swap if/else bodies; use a ternary.
4. Low half first in packed args: `lo | (hi << 16)`, not `(hi << 16) | lo`
   (sub_080A4980).

## Step 3: stop rule (bounded mode)

In bounded mode, stop after about 30 compiles without lowering the insn-diff count.
In long-form mode this is a plateau report, not a stop; change lever family and continue
until the remaining diff is proven closed. Report:
- the best file;
- the insn-diff count;
- for each remaining diff block, its category letter and the rewrites already tried;
- the `regalloc_report.py` lines for the swapped pseudos.

A report in that form lets the next attempt start at the right lever.

## Round-5 levers (2026-11-25, ~35 matches)

Each of these was the decisive fix in at least one match; check them before a long sweep.

| Symptom | Lever | Example |
|---|---|---|
| Gate byte (`[rX,#2] & 8`) and a following pool load are one register lower than retail | The function is really **2-arg**: add a `u32` parameter and forward it to a callee that ignores the register. `r1` stays live across the gate and pushes the loads up. Verify the real arity from callers/callee prototypes first. | `sub_0803CC40`, `sub_0803CF00`, `sub_0803C168`, `sub_0804CDB4` |
| A ternary/arg temp needs r2 but always gets r1 | Make an argument of the **last call before it** a non-register expression (`slot & 0xFF`, a `u16`/`u32` cast). `precompute_register_parameters()` emits a `copy_to_mode_reg`; local-alloc homes it in r1 and its live range becomes a `hard_reg_conflict`, forcing the temp to r2. | `sub_0803D1B0`, `sub_08042C54`, `sub_0804DD4C` |
| Preheader/pool constant is hoisted in the wrong order | Use a **symbol-relative struct member** (`gData_X.unk5610_slots[i + 11*side]`), not a local base plus an inline constant. agbcc then hoists `&gData_X`, the bitfield read and the add in retail's order. | `sub_08031B24`, `sub_08034230` |
| Retail re-issues a load; ours CSEs the second use into the value | **Delete the named local** and repeat the array/struct expression. The address pseudo stays live and the load is re-emitted. | `sub_0803B5F4` |
| A no-op SI→HI conversion changes the arg-copy order | Declare the callee's parameter `u32` instead of the natural `u16`. | `sub_0803D1B0` |
| Two `compare`s share a masked value in retail, ours recomputes in r0 | Use the **same literal** in both places (`x & 0x7F` twice); cse keeps the shared constant in r3 and regmove ties the second AND to it. | `sub_0803123C` |
| `ands`/`eors` destination lands on the constant instead of a plain REG | Route the variable through a SImode local (`b0 = a->unk0_0; bit = (b0 ^ 1) << 7;`) so regmove can tie to operand 1. | `sub_0804A8D4` |
| 9-bit field load is `ldr` where retail has `ldrh` | agbcc only narrows a bitfield load when `bitpos % 16 == 0`; read the plain halfword and shift (`((u32)h << 21) >> 22`). | `sub_0803E0CC` |
| Each arm's return is sunk past the other arm | Write only a conditional `return 1` in each arm and one shared `return 0` after the block. | `sub_0802CB88` |
| Loop.c pass 2 hoists a constant pass 1 kept | Changing the loop counter/bound type changes `insn_count` in the hoist test (`threshold * savings * lifetime >= insn_count`). | (open) `sub_08033EAC` |

Retries are worth it: four of the batch-5 matches were re-attempts parked 1–2 rounds earlier, solved by one of the levers above on the first compile.
