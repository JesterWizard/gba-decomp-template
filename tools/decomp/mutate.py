#!/usr/bin/env python3
"""Automated mutation search over parked drafts (src/decompiled/).

Greedy steepest-ascent search over source mutations that have produced
matches for agbcc:

  * retype a parameter or a function-scope local (u8/s8/u16/s16/u32/s32)
  * remove a narrowing cast  `(u8)`, `(u16)`, ...
  * wrap one simple statement in `do { stmt } while (0);`  (depth 1 or 2)
  * move one function-scope declaration to another slot in the block

Each step evaluates every single mutation of the current text and keeps the
best by (byte score, -instruction diff). When no single mutation improves,
a pair pass tries the top singles of the base combined with one more
mutation (changes that only help together).

No model tokens: it only compiles.  Results go to build/mutate/:
  results.tsv          fn, base, best, status, mutations, seconds
  <fn>.c               best text for every improved function
  MATCHES              one line per full match found

Usage:
  python3 tools/decomp/mutate.py                      # all parked drafts
  python3 tools/decomp/mutate.py sub_0800E1B0 ...     # named functions
  python3 tools/decomp/mutate.py sub_X=path/to/draft.c # explicit source file
  python3 tools/decomp/mutate.py --budget 300 --jobs 4
  python3 tools/decomp/mutate.py --park               # park improvements
"""
from __future__ import annotations

import argparse
import difflib
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "decomp"))
os.chdir(ROOT)

import match_function as mf  # noqa: E402

OUT = ROOT / "build" / os.environ.get("MUTATE_OUT", "mutate")
DRAFTS = ROOT / "src" / "decompiled"
MATCH = 10**6
TY = r"(?:u32|s32|int|u16|s16|u8|s8)"
WIDE = ("u32", "s32", "int")
NARROW = ("u16", "s16", "u8", "s8")


# ---------------------------------------------------------------- scoring
def dis(blob: bytes) -> list[str]:
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "x.bin"
        p.write_bytes(blob)
        o = subprocess.run(
            ["arm-none-eabi-objdump", "-D", "-b", "binary", "-m", "arm",
             "-M", "force-thumb", str(p)],
            capture_output=True, text=True).stdout
    out = []
    for line in o.splitlines():
        m = re.match(r"\s*[0-9a-f]+:\s+([0-9a-f]{4}(?: [0-9a-f]{4})?)\s+(.*)", line)
        if not m:
            continue
        s = m.group(2).split(";")[0].strip()
        s = re.sub(r"\b[0-9a-f]{2,}\s*<.*>", "T", s)
        s = re.sub(r"^(b[\w.]*\s+)(0x)?[0-9a-f]+$", r"\1T", s)
        s = re.sub(r"\[pc, #\d+\].*", "[pc]", s)
        out.append(s)
    return out


class Scorer:
    def __init__(self, fn: str, tmpdir: Path):
        self.fn = fn
        self.tmp = tmpdir / f"_{fn}.c"
        self.cache: dict[str, tuple[int, int] | None] = {}
        self.want_dis: list[str] | None = None
        self.identical = False

    def __call__(self, text: str):
        if text in self.cache:
            return self.cache[text]
        self.tmp.write_text(text)
        try:
            got, want, info = mf.compile_and_score(self.fn, self.tmp, quiet=True)
        except Exception:
            self.cache[text] = None
            return None
        st = info.get("status")
        if st == "matched":
            r = (MATCH, 0)
        elif st == "identical_diff":
            # only pool/reloc words differ: usually an undefined gData symbol
            self.identical = True
            r = (MATCH - 1, 0)
        else:
            sc = int(str(info["score"]).split("/")[0])
            if self.want_dis is None:
                self.want_dis = dis(want)
            b = dis(got)
            sm = difflib.SequenceMatcher(None, self.want_dis, b, autojunk=False)
            d = sum(max(i2 - i1, j2 - j1)
                    for t, i1, i2, j1, j2 in sm.get_opcodes() if t != "equal")
            r = (sc, -d)
        self.cache[text] = r
        return r


# ---------------------------------------------------------------- parsing
def fnspan(s: str, fn: str):
    m = re.search(r"^[\w \*]*\b" + fn + r"\(", s, re.M)
    if not m:
        raise ValueError("function not found")
    st = m.start()
    b = s.index("{", m.end())
    d = 0
    for i in range(b, len(s)):
        if s[i] == "{":
            d += 1
        elif s[i] == "}":
            d -= 1
            if d == 0:
                return st, b, i + 1
    return st, b, len(s)


KW = re.compile(r"^(return|break|continue|goto|while|else|do|if|for|switch|case|default)\b")
DECL = re.compile(r"^(?:const\s+|volatile\s+|static\s+|struct\s+|union\s+|enum\s+)*"
                  r"[A-Za-z_]\w*(?:\s+[A-Za-z_]\w*)*\s+\**\s*[A-Za-z_]\w*\s*(=|\[|,|$)")


def stmts(s: str, b: int, e: int):
    """Spans of simple statements inside the body [b, e)."""
    res = []
    depth = 0
    bnd = b + 1
    stack = []
    i = b + 1
    while i < e - 1:
        c = s[i]
        if c == "(":
            stack.append(i)
            depth += 1
        elif c == ")":
            depth -= 1
            o = stack.pop() if stack else i
            if depth == 0:
                pre = s[bnd:o].strip()
                if re.search(r"(^|\s|\})(if|while|for|switch)$", pre):
                    bnd = i + 1
        elif depth == 0 and c in "{}":
            bnd = i + 1
        elif depth == 0 and c == ";":
            st = bnd
            seg = s[st:i]
            while True:
                m = re.match(r"\s*(else\b|do\b|case [^:;]+:|default\s*:)", seg)
                if not m:
                    break
                st += m.end()
                seg = s[st:i]
            t = seg.strip()
            if t and not KW.match(t) and not DECL.match(t):
                res.append((st + (len(seg) - len(seg.lstrip())), i + 1))
            bnd = i + 1
        elif (depth == 0 and s.startswith("else", i)
              and not (s[i - 1].isalnum() or s[i - 1] == "_")
              and not (s[i + 4].isalnum() or s[i + 4] == "_")):
            bnd = i + 4
        i += 1
    return res


def decl_block(s: str, b: int, e: int):
    """Line spans of the leading function-scope declarations."""
    lines = []
    pos = s.index("\n", b) + 1
    while pos < e:
        nl = s.find("\n", pos)
        if nl < 0:
            break
        line = s[pos:nl]
        t = line.strip()
        if not t:
            pos = nl + 1
            if lines:
                break
            continue
        if line.startswith("    ") and not line.startswith("     ") \
                and t.endswith(";") and DECL.match(t) and not KW.match(t):
            lines.append((pos, nl + 1))
            pos = nl + 1
            continue
        break
    return lines


# ---------------------------------------------------------------- mutations
MC = "/* match-compiler: old_agbcc */"
OPND = r"[A-Za-z_][\w]*(?:(?:->|\.)\w+|\[\w+\])*|0x[0-9A-Fa-f]+|\d+"
CMP = re.compile(r"(?<![\w>.\]])(" + OPND + r") (==|!=|<=|>=|<|>) (" + OPND + r")(?![\w\[(.-])")
COMM = re.compile(r"(?<![\w>.\]*/%<-])(" + OPND + r") ([+&|^*]) (" + OPND + r")(?![\w\[(.*/%-])")
CMPK = re.compile(r"(?<![\w>.\]])(" + OPND + r") (<=|>=|<|>) (0x[0-9A-Fa-f]+|\d+)(?![\w\[(.-])")
FLIP = {"==": "==","!=": "!=", "<": ">", ">": "<", "<=": ">=", ">=": "<="}
def mutations(s: str, fn: str):
    try:
        st, b, e = fnspan(s, fn)
    except ValueError:
        return
    # retype params
    for m in re.finditer(r"\b(" + TY + r") ([A-Za-z_]\w*)(?=\s*[,)])", s[st:b]):
        yield from _retypes(s, st + m.start(1), st + m.end(1), m.group(1), m.group(2))
    # retype function-scope locals
    for m in re.finditer(r"^    (" + TY + r") ([A-Za-z_]\w*)(?=\s*[;=])", s[b:e], re.M):
        yield from _retypes(s, b + m.start(1), b + m.end(1), m.group(1), m.group(2))
    # cast removal
    for m in re.finditer(r"\((?:u8|u16|s16|s8|u32|s32|int)\)(?=[\w(])", s[b:e]):
        a = b + m.start()
        yield f"cast-{m.group(0)}@{a}", s[:a] + s[a + len(m.group(0)):]
    # statement wraps
    sp = stmts(s, b, e)
    for d in (1, 2):
        for i, (a, z) in enumerate(sp):
            t = s[a:z]
            desc = t[:50].replace("\n", " ")
            yield f"wrap{d} {desc}", s[:a] + "do { " * d + t + " } while (0);" * d + s[z:]
    # swap adjacent simple statements in the same block
    for (a1, z1), (a2, z2) in zip(sp, sp[1:]):
        gap = s[z1:a2]
        t1, t2 = s[a1:z1], s[a2:z2]
        if gap.strip() == "" and "\n" in gap and _independent(t1, t2):
            yield f"swap {t1[:30]} <> {t2[:30]}", s[:a1] + t2 + gap + t1 + s[z2:]
    # flip comparison operands (simple operands only)
    for m in CMP.finditer(s, b, e):
        l, op, r = m.group(1), m.group(2), m.group(3)
        a = m.start()
        yield f"flip {m.group(0)[:40]}", s[:a] + f"{r} {FLIP[op]} {l}" + s[m.end():]
    # `x == 0` <-> `!x` style tests in conditions
    for m in re.finditer(r"\((" + OPND + r") == 0\)", s[b:e]):
        a = b + m.start()
        yield f"not {m.group(1)[:30]}", s[:a] + f"(!{m.group(1)})" + s[a + len(m.group(0)):]
    for m in re.finditer(r"\((" + OPND + r") != 0\)", s[b:e]):
        a = b + m.start()
        yield f"truth {m.group(1)[:30]}", s[:a] + f"({m.group(1)})" + s[a + len(m.group(0)):]
    # swap if/else branches under the negated condition
    for a, desc, t in _ifelse_swaps(s, b, e):
        yield desc, t
    # narrowing cast on a plain assignment's right-hand side
    for m in ASSIGN.finditer(s, b, e):
        rhs = m.group(2)
        if (rhs.lstrip().startswith("(") or not re.fullmatch(r"[A-Za-z_]\w*", m.group(1))
                or re.fullmatch(r"\s*(0x[0-9A-Fa-f]+|\d+)\s*", rhs)):
            continue
        a = m.start(2)
        for ty in ("u8", "u16"):
            yield f"rcast ({ty}) {m.group(1)[:20]}", s[:a] + f"({ty})(" + rhs + ")" + s[m.end(2):]
    # signedness cast on a comparison's left operand
    for m in CMP.finditer(s, b, e):
        a = m.start(1)
        for ty in ("u32", "s32"):
            yield f"ccast ({ty}) {m.group(0)[:30]}", s[:a] + f"({ty})" + s[a:]
    # ++ / += 1 spellings
    for m in re.finditer(r"(?<![\w+])([A-Za-z_]\w*)(\+\+|--);", s[b:e]):
        a, z = b + m.start(), b + m.end()
        n, op = m.group(1), m.group(2)
        yield f"incr {n}", s[:a] + f"{n} {op[0]}= 1;" + s[z:]
        yield f"preinc {n}", s[:a] + f"{op}{n};" + s[z:]
    for m in re.finditer(r"(?<![\w.>])([A-Za-z_]\w*) ([+-])= 1;", s[b:e]):
        a, z = b + m.start(), b + m.end()
        yield f"postinc {m.group(1)}", s[:a] + f"{m.group(1)}{m.group(2) * 2};" + s[z:]
    # loop shape rewrites
    for desc, t in _loop_rewrites(s, b, e):
        yield desc, t
    # commute simple operands of commutative operators
    for m in COMM.finditer(s, b, e):
        l, op, r = m.group(1), m.group(2), m.group(3)
        if l == r or re.fullmatch(r"0x[0-9A-Fa-f]+|\d+", l) or re.fullmatch(r"0x[0-9A-Fa-f]+|\d+", r) \
                or not _bounded(s, m.start(), m.end()):
            continue
        yield f"commute {m.group(0)[:30]}", s[:m.start()] + f"{r} {op} {l}" + s[m.end():]
    # off-by-one constant spelling of a comparison
    for m in CMPK.finditer(s, b, e):
        v, op, k = m.group(1), m.group(2), m.group(3)
        n = int(k, 0)
        alt = {"<": ("<=", n - 1), "<=": ("<", n + 1), ">": (">=", n + 1), ">=": (">", n - 1)}[op]
        if alt[1] < 0 or alt[1] >= 2**31 or not _bounded(s, m.start(), m.end()):
            continue
        nk = hex(alt[1]) if k.lower().startswith("0x") else str(alt[1])
        yield f"cconst {m.group(0)[:30]}", s[:m.start()] + f"{v} {alt[0]} {nk}" + s[m.end():]
    # shift <-> multiply by a power of two
    for m in re.finditer(r"(?<![\w)\]])(" + OPND + r") << (\d)\b(?!\s*[|&+])", s[b:e]):
        a, z = b + m.start(), b + m.end()
        if not _bounded(s, a, z):
            continue
        yield f"shmul {m.group(0)[:30]}", s[:a] + f"{m.group(1)} * {1 << int(m.group(2))}" + s[z:]
    for m in re.finditer(r"(?<![\w)\]])(" + OPND + r") \* (2|4|8|16|32|64|128|256)\b", s[b:e]):
        a, z = b + m.start(), b + m.end()
        if not _bounded(s, a, z):
            continue
        yield f"mulsh {m.group(0)[:30]}", s[:a] + f"{m.group(1)} << {int(m.group(2)).bit_length() - 1}" + s[z:]
    # x = x OP y;  <->  x OP= y;
    for m in re.finditer(r"(?<=[;{}\n])([ \t]*)(" + OPND + r") = \2 (\+|-|&|\||\^|<<|>>|\*) ([^;]+);", s[b:e]):
        a, z = b + m.start(), b + m.end()
        rhs = m.group(4).strip()
        whole = rhs.startswith("(") and _match(rhs, 0, "(", ")") == len(rhs) - 1
        if not (re.fullmatch(OPND, rhs) or whole):
            continue
        yield f"compound {m.group(2)[:20]}", s[:a] + f"{m.group(1)}{m.group(2)} {m.group(3)}= {m.group(4)};" + s[z:]
    for m in re.finditer(r"(?<=[;{}\n])([ \t]*)(" + OPND + r") (\+|-|&|\||\^|<<|>>|\*)= ([^;]+);", s[b:e]):
        a, z = b + m.start(), b + m.end()
        rhs = m.group(4)
        if m.group(3) in ("-", "<<", ">>", "*") and re.search(r"[-+&|^<>*/]", rhs):
            rhs = f"({rhs})"
        yield f"expand {m.group(2)[:20]}", s[:a] + f"{m.group(1)}{m.group(2)} = {m.group(2)} {m.group(3)} {rhs};" + s[z:]
    # (u8)(e) <-> (e) & 0xFF
    for m in re.finditer(r"\((u8|u16)\)\(", s[b:e]):
        a = b + m.start()
        j = _match(s, b + m.end() - 1, "(", ")")
        if j < 0:
            continue
        msk = "0xFF" if m.group(1) == "u8" else "0xFFFF"
        yield f"mask {m.group(1)}@{a}", s[:a] + "(" + s[b + m.end() - 1:j + 1] + f" & {msk})" + s[j + 1:]
    for m in re.finditer(r"\((" + OPND + r") & (0xFF|0xff|0xFFFF|0xffff)\)", s[b:e]):
        a, z = b + m.start(), b + m.end()
        ty = "u8" if len(m.group(2)) == 4 else "u16"
        yield f"unmask {m.group(1)[:20]}", s[:a] + f"(({ty}){m.group(1)})" + s[z:]
    # x = c ? a : b;  ->  if (c) x = a; else x = b;
    for m in re.finditer(r"(?<=[;{}\n])([ \t]*)(" + OPND + r") = ([^;?]+?) \? ([^;:]+?) : ([^;]+);", s[b:e]):
        a, z = b + m.start(), b + m.end()
        ind, x = m.group(1), m.group(2)
        c = m.group(3).strip()
        if c.startswith("(") and _match(c, 0, "(", ")") == len(c) - 1:
            c = c[1:-1]
        yield f"tern {x[:20]}", (s[:a] + f"{ind}if ({c}) {{\n{ind}    {x} = {m.group(4)};\n{ind}}} else {{\n"
                                 f"{ind}    {x} = {m.group(5)};\n{ind}}}" + s[z:])
    # toggle the per-function compiler
    if MC in s:
        yield "compiler agbcc", s.replace(MC + "\n", "").replace(MC, "")
    else:
        yield "compiler old_agbcc", MC + "\n" + s
    # declaration moves
    dl = decl_block(s, b, e)
    if 2 <= len(dl) <= 14:
        texts = [s[a:z] for a, z in dl]
        head, tail = s[:dl[0][0]], s[dl[-1][1]:]
        for i in range(len(texts)):
            for j in range(len(texts)):
                if i == j:
                    continue
                order = texts[:i] + texts[i + 1:]
                order.insert(j, texts[i])
                name = texts[i].strip()[:30]
                yield f"move {name} ->{j}", head + "".join(order) + tail


NEG = {"==": "!=", "!=": "==", "<": ">=", ">=": "<", ">": "<=", "<=": ">"}


def _bounded(s, a, z):
    """The span s[a:z] is a whole operand: delimiters (not operators) on both sides."""
    i = a - 1
    while i >= 0 and s[i] in " \t\n":
        i -= 1
    pre = s[max(0, i - 5):i + 1]
    j = z
    while j < len(s) and s[j] in " \t\n":
        j += 1
    post = s[j:j + 2]
    ok_pre = (pre[-1:] in ("(", ",", "[", "?", ":", ";", "{") or pre.endswith(("&&", "||", "return"))
              or (pre[-1:] == "=" and pre[-2:-1] not in "=!<>"))
    ok_post = post[:1] in (")", ",", ";", "]", "?", ":") or post in ("&&", "||")
    return ok_pre and ok_post


def _match(s, i, o, c):
    d = 0
    for k in range(i, len(s)):
        if s[k] == o:
            d += 1
        elif s[k] == c:
            d -= 1
            if d == 0:
                return k
    return -1


def _ifelse_swaps(s, b, e):
    """`if (c) { A } else { B }`  ->  `if (!c) { B } else { A }` (braced, not else-if)."""
    for m in re.finditer(r"\bif \(", s[b:e]):
        i = b + m.end() - 1
        j = _match(s, i, "(", ")")
        if j < 0:
            continue
        k = j + 1
        while s[k] == " ":
            k += 1
        if s[k] != "{":
            continue
        k2 = _match(s, k, "{", "}")
        rest = s[k2 + 1:k2 + 40]
        em = re.match(r"\s*else\s*\{", rest)
        if not em:
            continue
        l = k2 + 1 + em.end() - 1
        l2 = _match(s, l, "{", "}")
        cond = s[i + 1:j]
        cm = re.fullmatch(r"(" + OPND + r") (==|!=|<=|>=|<|>) (" + OPND + r")", cond)
        if cm:
            nc = f"{cm.group(1)} {NEG[cm.group(2)]} {cm.group(3)}"
        elif re.fullmatch(r"!\(?" + OPND + r"\)?", cond):
            nc = cond[1:]
        elif re.fullmatch(OPND, cond):
            nc = "!" + cond
        else:
            nc = f"!({cond})"
        A, B = s[k + 1:k2], s[l + 1:l2]
        t = s[:i + 1] + nc + ") {" + B + "} else {" + A + s[l2:]
        yield i, f"ifswap {cond[:40]}", t


ASSIGN = re.compile(r"(?<=[;{}\n])[ \t]*([A-Za-z_]\w*(?:(?:->|\.)\w+|\[\w+\])*) = ([^;=][^;]*);")


def _split3(h):
    """Split a for-header on its two top-level semicolons."""
    parts, d, cur = [], 0, ""
    for ch in h:
        if ch == "(":
            d += 1
        elif ch == ")":
            d -= 1
        if ch == ";" and d == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return parts if len(parts) == 3 else None


def _loop_rewrites(s, b, e):
    # for (i; c; st) { B }  ->  i; while (c) { B st; }   (no continue in B)
    for m in re.finditer(r"\bfor \(", s[b:e]):
        i = b + m.end() - 1
        j = _match(s, i, "(", ")")
        if j < 0:
            continue
        k = j + 1
        while s[k] == " ":
            k += 1
        if s[k] != "{":
            continue
        k2 = _match(s, k, "{", "}")
        hdr = _split3(s[i + 1:j])
        body = s[k + 1:k2]
        if not hdr or "continue" in body or not hdr[1].strip():
            continue
        init, cond, step = (x.strip() for x in hdr)
        ind = re.search(r"([ \t]*)$", s[:b + m.start()]).group(1)
        pre = (init + ";\n" + ind) if init else ""
        tail = (ind + "    " + step + ";\n" + ind) if step else ind
        body2 = body.rstrip() + "\n" + tail
        yield f"for2while {cond[:30]}", s[:b + m.start()] + pre + f"while ({cond}) {{" + body2 + "}" + s[k2 + 1:]
        # also the guarded do-while form
        yield f"for2do {cond[:30]}", (s[:b + m.start()] + pre + f"if ({cond}) {{\n{ind}    do {{"
                                      + body2 + f"    }} while ({cond});\n{ind}}}" + s[k2 + 1:])
    # while (c) { B }  ->  if (c) { do { B } while (c); }
    for m in re.finditer(r"(?<![}\w] )\bwhile \(", s[b:e]):
        st = b + m.start()
        if re.search(r"}\s*$", s[:st]):
            continue  # the tail of a do-while
        i = b + m.end() - 1
        j = _match(s, i, "(", ")")
        if j < 0:
            continue
        k = j + 1
        while s[k] == " ":
            k += 1
        if s[k] != "{":
            continue
        k2 = _match(s, k, "{", "}")
        cond, body = s[i + 1:j], s[k + 1:k2]
        if "continue" in body:
            continue
        yield f"while2do {cond[:30]}", s[:st] + f"if ({cond}) {{ do {{" + body + f"}} while ({cond}); }}" + s[k2 + 1:]


def _writes(t):
    m = re.match(r"\s*([A-Za-z_]\w*)[^;=]*?(?:[-+*/&|^]|<<|>>)?=(?!=)", t)
    w = {m.group(1)} if m else set()
    w |= set(re.findall(r"([A-Za-z_]\w*)\s*(?:\+\+|--)", t))
    return w


def _independent(t1, t2):
    """Cheap check that two statements commute (no shared written names, not two calls)."""
    if re.search(r"\w\s*\(", t1) and re.search(r"\w\s*\(", t2):
        return False
    n1 = set(re.findall(r"[A-Za-z_]\w*", t1))
    n2 = set(re.findall(r"[A-Za-z_]\w*", t2))
    return not (_writes(t1) & n2) and not (_writes(t2) & n1)


def _retypes(s, a, z, ty, name):
    nts = NARROW if ty in WIDE else ("u32", "s32") + tuple(t for t in NARROW if t != ty)
    for nt in nts:
        yield f"type {name} {ty}->{nt}", s[:a] + nt + s[z:]


# ---------------------------------------------------------------- search
KINDS: tuple = ()


def search(fn: str, budget: float, pair_budget: float):
    t0 = time.time()
    path = DRAFTS / f"{fn}.c"
    if "=" in fn:
        fn, path = fn.split("=", 1)
        path = Path(path)
    src = path.read_text()
    tmpdir = Path(tempfile.mkdtemp(prefix="mutate_"))
    ev = Scorer(fn, tmpdir)
    base = ev(src)
    if base is None:
        return fn, "ERR", "", "", 0
    cur, ck, log = src, base, []
    singles = []
    first = True
    while ck[0] < MATCH and time.time() - t0 < budget:
        best = None
        for desc, t in mutations(cur, fn):
            if time.time() - t0 > budget:
                break
            if first and KINDS and not desc.startswith(KINDS):
                continue
            k = ev(t)
            if k is None:
                continue
            if first:
                singles.append((k, desc, t))
            if k > ck and (best is None or k > best[0]):
                best = (k, desc, t)
                if k[0] >= MATCH:
                    break
        first = False
        if not best:
            break
        ck, desc, cur = best
        log.append(desc)
    if ck[0] < MATCH:
        t1 = time.time()
        for k, desc, t in sorted(singles, key=lambda x: x[0], reverse=True)[:15]:
            if time.time() - t1 > pair_budget:
                break
            for d2, t2 in mutations(t, fn):
                if time.time() - t1 > pair_budget:
                    break
                k2 = ev(t2)
                if k2 is not None and k2 > ck:
                    ck, cur, log = k2, t2, [desc, d2]
                    if k2[0] >= MATCH:
                        break
            if ck[0] >= MATCH:
                break
    for f in tmpdir.iterdir():
        f.unlink()
    tmpdir.rmdir()
    if ck[0] >= MATCH:
        status = "MATCH"
    elif ck[0] == MATCH - 1:
        status = "identical_diff"
    else:
        status = "improved" if ck > base else "same"
    if ck > base:
        (OUT / f"{fn}.c").write_text(cur)
    return fn, f"{base[0]}/{-base[1]}", f"{ck[0]}/{-ck[1]}", status, " ; ".join(log), int(time.time() - t0)


def _worker(args):
    global KINDS
    fn, budget, pair_budget, kinds = args
    KINDS = kinds
    try:
        return search(fn, budget, pair_budget)
    except Exception as exc:  # keep the batch going
        return fn.split("=")[0], "ERR", "", "", str(exc)[:80], 0


def park():
    """Park every improved build/mutate/<fn>.c over its draft (never a match)."""
    import shlex
    res = OUT / "results.tsv"
    for line in res.read_text().splitlines():
        p = line.split("\t")
        if len(p) < 4 or p[3] not in ("improved", "MATCH", "identical_diff"):
            continue
        fn = p[0]
        f = OUT / f"{fn}.c"
        if not f.exists() or not (DRAFTS / f"{fn}.c").exists():
            continue
        q = re.search(r'name\s*=\s*"' + fn + r'"[^\[]*?score\s*=\s*"\d+/(\d+)"',
                      (ROOT / "docs" / "decomp-queue.toml").read_text())
        score = p[2].split("/")[0] + (f"/{q.group(1)}" if q else "")
        subprocess.run(["python3", "tools/decomp/park_wip.py", fn, str(f),
                        "--status", "mutate.py", "--score", score,
                        "--next", "see mutate notes"], capture_output=True)
        with open(DRAFTS / f"{fn}.md", "a") as md:
            md.write(f"\n## mutate.py\n{p[1]} -> {p[2]} (bytes/instr diff): {p[4]}\n")
        print("parked", fn, shlex.quote(p[4])[:80])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("fns", nargs="*")
    ap.add_argument("--budget", type=float, default=180)
    ap.add_argument("--pair-budget", type=float, default=120)
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 0))
    ap.add_argument("--park", action="store_true", help="park improvements from results.tsv")
    ap.add_argument("--kinds", default="", help="comma-separated mutation prefixes the first step is limited to")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if a.park:
        park()
        return
    fns = a.fns or sorted(p.stem for p in DRAFTS.glob("sub_*.c"))
    res = OUT / "results.tsv"
    done = set()
    if res.exists():
        done = {l.split("\t")[0] for l in res.read_text().splitlines() if l}
    todo = [f for f in fns if f not in done]
    tasks = [(f, a.budget, a.pair_budget, tuple(k for k in a.kinds.split(",") if k)) for f in todo]
    with open(res, "a") as out, ThreadPoolExecutor(max_workers=a.jobs) as pool:
        for r in pool.map(_worker, tasks):
            out.write("\t".join(map(str, r)) + "\n")
            out.flush()
            if r[3] in ("MATCH", "identical_diff"):
                with open(OUT / "MATCHES", "a") as m:
                    m.write(f"{r[0]}\t{r[3]}\t{r[4]}\n")
            print(*r, sep="\t", flush=True)


if __name__ == "__main__":
    main()
