"""Proves that a register changes at most one bit per clock (Gray coding).

A multi-bit value may cross clock domains through per-bit synchronizers only
if no two of its bits ever change in the same cycle.  Matching the textbook
``bin ^ (bin >> 1)`` shape misses real encoders (reflected codes for
non-power-of-two depths, encoders written as functions or lookup tables), so
the property is checked on the logic itself:

1. Take the register and the same-clock registers its next value depends on
   (typically the binary counter next to a Gray pointer).  Everything else in
   the fan-in is left free, which can only add behaviours.
2. Build the truth table of every next-state bit.  Tables are Python integers
   used as bit vectors, one bit per input assignment, so a whole table is
   computed with a few big-integer operations per gate.
3. Find the reset state, walk every reachable state, and check each step.

The result is a proof when it succeeds.  When it fails only because of the
freed signals, the caller falls back to structural matching.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

from .netlist import Bit, Cell, Seq, is_const

MAX_VARS = 20          # 1M-entry truth tables, 128 KB each
MAX_STEPS = 400_000    # state x input combinations walked


class _Unsupported(Exception):
    pass


@dataclass
class GrayResult:
    verdict: str            # proven | refuted | unknown
    text: str = ""
    exact: bool = False     # no signal had to be freed
    states: int = 0


class _Tables:
    """Truth-table evaluation of a combinational cone over ``k`` variables."""

    def __init__(self, analyzer, var_bits: List[int], support: Optional[Set[int]] = None):
        self.a = analyzer
        # When given, the only bits the wanted outputs depend on.  Cells are
        # evaluated a word at a time, so other bits get touched too; their
        # value cannot matter and is taken as 0.
        self.support = support
        self.nl = analyzer.nl
        self.k = len(var_bits)
        self.size = 1 << self.k
        self.ALL = (1 << self.size) - 1
        self.memo: Dict[int, int] = {}
        self.var_of: Dict[int, int] = {}
        for i, b in enumerate(var_bits):
            self.var_of[b] = i
            self.memo[b] = self.pattern(i)

    def pattern(self, i: int) -> int:
        half = 1 << i
        unit = ((1 << half) - 1) << half
        rep = self.ALL // ((1 << (2 * half)) - 1)
        return unit * rep

    # ----------------------------------------------------------- operators

    def inv(self, x: int) -> int:
        return self.ALL ^ x

    def mux(self, s: int, a: int, b: int) -> int:
        return (a & (self.ALL ^ s)) | (b & s)

    def vec(self, bits: List[Bit]) -> List[int]:
        return [self.bit(b) for b in bits]

    @staticmethod
    def ext(v: List[int], w: int, signed: bool) -> List[int]:
        if len(v) >= w:
            return v[:w]
        fill = v[-1] if (signed and v) else 0
        return v + [fill] * (w - len(v))

    def add(self, a: List[int], b: List[int], carry: int) -> Tuple[List[int], int]:
        out = []
        for x, y in zip(a, b):
            t = x ^ y
            out.append(t ^ carry)
            carry = (x & y) | (carry & t)
        return out, carry

    def reduce_or(self, v: List[int]) -> int:
        r = 0
        for x in v:
            r |= x
        return r

    def reduce_and(self, v: List[int]) -> int:
        r = self.ALL
        for x in v:
            r &= x
        return r

    def less(self, a: List[int], b: List[int], signed: bool) -> int:
        if signed and a:
            a = a[:-1] + [self.inv(a[-1])]
            b = b[:-1] + [self.inv(b[-1])]
        _, carry = self.add(a, [self.inv(x) for x in b], self.ALL)
        return self.inv(carry)          # a < b  <=>  no carry out of a - b

    def shift(self, a: List[int], amount: List[int], left: bool, fill: int) -> List[int]:
        w = len(a)
        cur = list(a)
        for j, s in enumerate(amount):
            if s == 0:
                continue
            step = 1 << j
            nxt = []
            for i in range(w):
                src = i - step if left else i + step
                moved = cur[src] if 0 <= src < w else fill
                nxt.append(self.mux(s, cur[i], moved))
            cur = nxt
        return cur

    # ------------------------------------------------------------ evaluation

    def bit(self, b: Bit) -> int:
        if is_const(b):
            return self.ALL if b == "1" else 0
        if b in self.memo:
            return self.memo[b]
        cv = self.a.cval(b)
        if cv is not None:
            self.memo[b] = self.ALL if cv else 0
            return self.memo[b]
        if self.support is not None and b not in self.support:
            self.memo[b] = 0
            return 0
        drv = self.nl.driver.get(b)
        if not drv:
            raise _Unsupported(f"undriven bit {b}")
        self.cell(drv[0])
        if b not in self.memo:
            raise _Unsupported(f"cell {drv[0].type}")
        return self.memo[b]

    def cell(self, c: Cell) -> None:
        t = c.type
        cn = c.conns
        y = cn.get("Y", [])
        yw = len(y)
        A = cn.get("A", [])
        B = cn.get("B", [])
        sa = bool(c.p("A_SIGNED"))
        sb = bool(c.p("B_SIGNED"))
        both = sa and sb

        def out(v: List[int]) -> None:
            v = self.ext(v, yw, False)
            for bit, val in zip(y, v):
                if not is_const(bit):
                    self.memo[bit] = val

        if t in ("$not", "$_NOT_"):
            out([self.inv(x) for x in self.ext(self.vec(A), yw, sa)])
        elif t in ("$pos", "$buf", "$_BUF_"):
            out(self.ext(self.vec(A), yw, sa))
        elif t == "$neg":
            v = [self.inv(x) for x in self.ext(self.vec(A), yw, sa)]
            out(self.add(v, [0] * yw, self.ALL)[0])
        elif t in ("$and", "$or", "$xor", "$xnor", "$_AND_", "$_OR_", "$_XOR_", "$_XNOR_",
                   "$_NAND_", "$_NOR_", "$_ANDNOT_", "$_ORNOT_"):
            w = max(yw, 1)
            a = self.ext(self.vec(A), w, sa)
            b = self.ext(self.vec(B), w, sb)
            if t in ("$and", "$_AND_"):
                out([p & q for p, q in zip(a, b)])
            elif t in ("$or", "$_OR_"):
                out([p | q for p, q in zip(a, b)])
            elif t in ("$xor", "$_XOR_"):
                out([p ^ q for p, q in zip(a, b)])
            elif t in ("$xnor", "$_XNOR_"):
                out([self.inv(p ^ q) for p, q in zip(a, b)])
            elif t == "$_NAND_":
                out([self.inv(p & q) for p, q in zip(a, b)])
            elif t == "$_NOR_":
                out([self.inv(p | q) for p, q in zip(a, b)])
            elif t == "$_ANDNOT_":
                out([p & self.inv(q) for p, q in zip(a, b)])
            else:
                out([p | self.inv(q) for p, q in zip(a, b)])
        elif t in ("$reduce_or", "$reduce_bool"):
            out([self.reduce_or(self.vec(A))])
        elif t == "$reduce_and":
            out([self.reduce_and(self.vec(A))])
        elif t in ("$reduce_xor", "$reduce_xnor"):
            r = 0
            for x in self.vec(A):
                r ^= x
            out([self.inv(r) if t == "$reduce_xnor" else r])
        elif t == "$logic_not":
            out([self.inv(self.reduce_or(self.vec(A)))])
        elif t in ("$logic_and", "$logic_or"):
            p, q = self.reduce_or(self.vec(A)), self.reduce_or(self.vec(B))
            out([p & q if t == "$logic_and" else p | q])
        elif t in ("$add", "$sub"):
            w = max(yw, len(A), len(B))
            a = self.ext(self.vec(A), w, both)
            b = self.ext(self.vec(B), w, both)
            if t == "$sub":
                out(self.add(a, [self.inv(x) for x in b], self.ALL)[0])
            else:
                out(self.add(a, b, 0)[0])
        elif t in ("$eq", "$ne", "$eqx", "$nex"):
            w = max(len(A), len(B))
            a = self.ext(self.vec(A), w, both)
            b = self.ext(self.vec(B), w, both)
            eq = self.reduce_and([self.inv(p ^ q) for p, q in zip(a, b)])
            out([eq if t in ("$eq", "$eqx") else self.inv(eq)])
        elif t in ("$lt", "$le", "$gt", "$ge"):
            w = max(len(A), len(B))
            a = self.ext(self.vec(A), w, both)
            b = self.ext(self.vec(B), w, both)
            if t == "$lt":
                out([self.less(a, b, both)])
            elif t == "$gt":
                out([self.less(b, a, both)])
            elif t == "$le":
                out([self.inv(self.less(b, a, both))])
            else:
                out([self.inv(self.less(a, b, both))])
        elif t in ("$shl", "$sshl", "$shr", "$sshr"):
            a = self.ext(self.vec(A), max(yw, len(A)), sa)
            amount = self.vec(B)
            if len(amount) > 8:
                raise _Unsupported("wide shift amount")
            if t in ("$shl", "$sshl"):
                out(self.shift(a, amount, True, 0))
            else:
                fill = a[-1] if (t == "$sshr" and sa and a) else 0
                out(self.shift(a, amount, False, fill))
        elif t in ("$shift", "$shiftx"):
            if sb and B and not (is_const(B[-1]) and B[-1] == "0"):
                raise _Unsupported("signed shift amount")
            a = self.ext(self.vec(A), max(yw, len(A)), sa)
            amount = self.vec(B)
            if len(amount) > 8:
                raise _Unsupported("wide shift amount")
            out(self.shift(a, amount, False, 0))
        elif t == "$mul":
            w = max(yw, 1)
            if w > 12:
                raise _Unsupported("wide multiplier")
            a = self.ext(self.vec(A), w, both)
            b = self.ext(self.vec(B), w, both)
            acc = [0] * w
            for j in range(w):
                part = [0] * j + [x & b[j] for x in a[:w - j]]
                acc = self.add(acc, part, 0)[0]
            out(acc)
        elif t in ("$mux", "$_MUX_"):
            res = []
            for p, q in zip(A, B):
                if p == "x":                 # don't-care branch: never chosen
                    res.append(self.bit(q))
                elif q == "x":
                    res.append(self.bit(p))
                else:
                    res.append(self.mux(self.bit(cn["S"][0]), self.bit(p), self.bit(q)))
            out(res)
        elif t == "$bwmux":
            out([self.mux(s, p, q) for s, p, q in zip(self.vec(cn["S"]), self.vec(A), self.vec(B))])
        elif t == "$pmux":
            w = len(A)
            cur = self.vec(A)
            bv = self.vec(B)
            for k, sbit in enumerate(cn["S"]):
                s = self.bit(sbit)
                cur = [self.mux(s, cur[i], bv[k * w + i]) for i in range(w)]
            out(cur)
        elif t == "$tribuf":
            out(self.vec(A))
        else:
            raise _Unsupported(f"cell {t}")


def _reset_value(s: Seq, i: int) -> Optional[int]:
    """Value position ``i`` takes on asynchronous reset, if known."""
    c = s.cell
    t = c.type
    if t in ("$adff", "$adffe", "$adlatch"):
        v = str(c.params.get("ARST_VALUE", "")).strip()
        if i < len(v):
            ch = v[len(v) - 1 - i]
            return 1 if ch == "1" else 0 if ch == "0" else None
    if t in ("$aldff", "$aldffe"):
        ad = c.conns.get("AD", [])
        if i < len(ad) and is_const(ad[i]) and ad[i] in "01":
            return int(ad[i])
    if t.startswith("$_DFF") and t.count("_") >= 3:
        pol = t.strip("$_").split("_")[-1]
        if len(pol) >= 3 and pol[2] in "01":
            return int(pol[2])
    return None


def _next_state(tt: _Tables, s: Seq, i: int) -> int:
    """Truth table of the value position ``i`` holds after the next clock."""
    c = s.cell
    cn = c.conns
    d = tt.bit(s.data[i][0]) if s.data[i] else tt.bit(s.q[i])
    q = tt.bit(s.q[i])
    t = c.type
    if t.startswith("$_"):
        if "E" in cn and ("DFFE" in t or "SDFFE" in t or "SDFFCE" in t):
            raise _Unsupported("gate-level enable flop")
        if t.startswith("$_SDFF"):
            raise _Unsupported("gate-level sync-reset flop")
        return d
    en = None
    if "EN" in cn and t in ("$dffe", "$adffe", "$sdffe", "$sdffce", "$dffsre", "$aldffe"):
        en = tt.bit(cn["EN"][0])
        if c.p("EN_POLARITY", 1) == 0:
            en = tt.inv(en)
    srst = None
    if "SRST" in cn and t in ("$sdff", "$sdffe", "$sdffce"):
        srst = tt.bit(cn["SRST"][0])
        if c.p("SRST_POLARITY", 1) == 0:
            srst = tt.inv(srst)
        v = str(c.params.get("SRST_VALUE", "")).strip()
        rv = tt.ALL if (i < len(v) and v[len(v) - 1 - i] == "1") else 0
    nxt = d
    if t == "$sdffce":                     # enable gates the reset as well
        nxt = tt.mux(srst, d, rv)
        return tt.mux(en, q, nxt) if en is not None else nxt
    if en is not None:
        nxt = tt.mux(en, q, nxt)
    if srst is not None:
        nxt = tt.mux(srst, nxt, rv)
    return nxt


def _state_choices(analyzer, reg: Seq, state: List[int]) -> List[List[int]]:
    """Sets of registers to track along with ``reg``, smallest first: the
    register alone, then with the counters of about its width that feed it
    (a Gray pointer and its binary twin), then with every register found."""
    nl = analyzer.nl
    n = len(reg.q)
    own = set(reg.q)
    direct: Set[int] = set()
    for i in range(n):
        direct |= analyzer.pin_cone(reg, i)
    twins: Dict[str, List[int]] = {}
    for b in state:
        if b in own or b not in direct:
            continue
        s, i = nl.qbit[b]
        if abs(len(s.q) - n) <= 1 and b in analyzer.pin_cone(s, i):
            twins.setdefault(s.cell.name, []).append(b)
    out = [list(reg.q)]
    for bits in twins.values():
        out.append(list(reg.q) + bits)
    if len(twins) > 1:
        out.append(list(reg.q) + [b for bits in twins.values() for b in bits])
    if len(state) > len(out[-1]):
        out.append(list(state))
    return out


def _cut_inputs(analyzer, state: List[int]) -> Optional[Tuple[List[int], Set[int]]]:
    """Signals to treat as free inputs: the first points, walking back from
    the state registers, whose logic no longer depends on that state.  Also
    returns every bit visited on the way, the support of the next state."""
    nl = analyzer.nl
    sset = set(state)
    cuts: Set[int] = set()
    seen: Set[int] = set()
    stack: List[Bit] = []
    for b in state:
        s, i = nl.qbit[b]
        stack += list(analyzer.pins(s, i))
    while stack:
        b = stack.pop()
        if is_const(b) or b in seen:
            continue
        seen.add(b)
        if b < 0:
            return None
        if b in sset or analyzer.cval(b) is not None:
            continue
        if analyzer.is_source(b) or not (analyzer.cone(b) & sset):
            cuts.add(b)
            continue
        if nl.async_mem_read(b) is not None:
            return None
        stack += analyzer.live_deps(b)
    return sorted(cuts), seen | sset


def prove_gray(analyzer, reg: Seq) -> GrayResult:
    nl = analyzer.nl
    n = len(reg.q)
    if reg.kind != "ff" or n < 2 or any(is_const(q) for q in reg.q):
        return GrayResult("unknown", "not a plain register")
    dom = analyzer.domain_of(reg)

    # variables: the register, plus everything its next value depends on
    leaves: Set[int] = set(reg.q)
    for i in range(n):
        leaves |= analyzer.pin_cone(reg, i)
    state: List[int] = list(reg.q)
    freed_regs = 0
    for b in sorted(leaves - set(reg.q)):
        if b < 0:
            continue
        owner = nl.qbit.get(b)
        if owner and owner[0].kind == "ff" and analyzer.domain_of(owner[0]) == dom \
                and analyzer.pin_cone(owner[0], owner[1]) <= leaves:
            state.append(b)
        elif b in nl.pi or (owner and analyzer.is_async(analyzer.domain_of(owner[0]), dom)):
            pass                            # truly free: an input or another clock domain
        else:
            freed_regs += 1                 # constrained in the design, free here
    inputs = sorted(leaves - set(state))
    k = len(state) + len(inputs)
    if k <= MAX_VARS and not any(b < 0 for b in leaves):
        return _walk(analyzer, reg, state, inputs, freed_regs)
    # Too much logic to enumerate input by input.  Most of it usually decides
    # only *when* the register moves and does not depend on the register
    # itself; each such piece becomes one free input.  That allows more
    # behaviour than the design has, so a proof still holds and a
    # counter-example does not.
    last = GrayResult("unknown", f"{k} variables is too many to enumerate")
    for candidate in _state_choices(analyzer, reg, state):
        found = _cut_inputs(analyzer, candidate)
        if found is None:
            last = GrayResult("unknown", "depends on a memory")
            continue
        cuts, support = found
        if len(candidate) + len(cuts) > MAX_VARS:
            continue
        res = _walk(analyzer, reg, candidate, cuts, freed_regs + 1, support)
        if res.verdict == "proven":
            return res
        if res.verdict == "refuted":
            last = GrayResult("unknown", "not proven: " + res.text)
    return last


def _walk(analyzer, reg: Seq, state: List[int], inputs: List[int], freed_regs: int,
          support: Optional[Set[int]] = None) -> GrayResult:
    nl = analyzer.nl
    n = len(reg.q)
    m = len(inputs)
    tt = _Tables(analyzer, inputs + state, support)  # inputs are the low variables

    try:
        nxt = []
        for b in state:
            s, i = nl.qbit[b]
            nxt.append(_next_state(tt, s, i))
    except _Unsupported as e:
        return GrayResult("unknown", str(e))
    except RecursionError:
        return GrayResult("unknown", "logic too deep")

    # reset state: asynchronous reset values, then a synchronous reset input
    init: List[Optional[int]] = []
    for b in state:
        s, i = nl.qbit[b]
        init.append(_reset_value(s, i))
    held: List[Tuple[int, int]] = []        # (input variable, inactive value)
    assumed: List[str] = []
    for v in range(m):
        pat = tt.pattern(v)
        for active in (1, 0):
            mask = pat if active else tt.ALL ^ pat
            consts: List[Optional[int]] = []
            for table in nxt:
                r = table & mask
                consts.append(0 if r == 0 else 1 if r == mask else None)
            if any(c is None for c in consts):
                continue
            if any(x is not None and x != c for x, c in zip(init, consts)):
                continue                    # forces a state other than reset: not a reset
            if all(x is None for x in init):
                init = list(consts)
            else:
                init = [c if x is None else x for x, c in zip(init, consts)]
            held.append((v, 1 - active))
            assumed.append(analyzer.sig(inputs[v])[0])
            break
    unknown = [j for j, x in enumerate(init) if x is None]
    if len(unknown) > 10:
        return GrayResult("unknown", "no reset state found")

    tables = [t.to_bytes((tt.size + 7) // 8, "little") for t in nxt]
    free_inputs = [v for v in range(m) if v not in {h[0] for h in held}]
    base = 0
    for v, val in held:
        base |= val << v
    combos = []
    for x in range(1 << len(free_inputs)):
        a = base
        for j, v in enumerate(free_inputs):
            if (x >> j) & 1:
                a |= 1 << v
        combos.append(a)

    nstate = len(state)

    def step(cur: int, a: int) -> int:
        idx = (cur << m) | a
        byte, bit = idx >> 3, idx & 7
        new = 0
        for j in range(nstate):
            if (tables[j][byte] >> bit) & 1:
                new |= 1 << j
        return new

    start: Set[int] = set()
    fixed = sum((x or 0) << j for j, x in enumerate(init))
    for x in range(1 << len(unknown)):
        s0 = fixed
        for j, pos in enumerate(unknown):
            if (x >> j) & 1:
                s0 |= 1 << pos
        start.add(s0)
    if unknown:
        # No reset value for some bits: the power-up state is arbitrary, so
        # the first clock is not judged.  Start from every state one clock
        # can produce instead.
        if len(start) * len(combos) > MAX_STEPS:
            return GrayResult("unknown", "no reset state found")
        start = {step(s0, a) for s0 in start for a in combos}

    rmask = (1 << n) - 1
    seen: Set[int] = set(start)
    frontier = list(start)
    steps = 0
    exact = freed_regs == 0 and not unknown
    while frontier:
        cur = frontier.pop()
        for a in combos:
            steps += 1
            new = step(cur, a)
            diff = (cur ^ new) & rmask
            if diff & (diff - 1):
                frm = format(cur & rmask, f"0{n}b")
                to = format(new & rmask, f"0{n}b")
                return GrayResult("refuted", f"it can go from {frm} to {to} in one clock",
                                  exact=exact, states=len(seen))
            if new not in seen:
                seen.add(new)
                frontier.append(new)
        if steps > MAX_STEPS:
            return GrayResult("unknown", "too many states to walk")
    values = len({s & rmask for s in seen})
    text = f"proven over {values} reachable values"
    if assumed:
        text += f", treating {', '.join(sorted(set(assumed)))} as reset"
    return GrayResult("proven", text, exact=exact, states=len(seen))
