"""Reset-domain crossing analysis.

An asynchronous reset changes the outputs of the flops it resets at a moment
that has nothing to do with their clock.  That is harmless for logic that is
reset by the same signal: it is being forced to a known value anyway.  It is a
hazard for logic that keeps running: a flop that samples one of those outputs
can go metastable, and a bus can be captured half old and half reset.

Every flop is given a reset domain, the set of signals that can assert its
asynchronous reset.  A path between two flops of the same clock is then a
reset-domain crossing if the source has a reset the destination is not also
held in.
"""
from __future__ import annotations

from collections import defaultdict, deque
from typing import Dict, FrozenSet, List, Set, Tuple

from .netlist import Seq, is_const

EMPTY: FrozenSet = frozenset()


class ResetAnalysis:
    def __init__(self, an) -> None:
        self.an = an
        self.nl = an.nl
        self._net_roots: Dict[int, FrozenSet[int]] = {}
        self._seq_roots: Dict[int, FrozenSet[int]] = {}
        self._implies: Dict[int, Set[int]] = defaultdict(set)
        self._succ: Dict[int, List[Tuple[Seq, int]]] = {}
        self._quiet: Set[int] = set()

    # ------------------------------------------------------------ reset roots

    def net_roots(self, rb) -> FrozenSet[int]:
        """Signals whose assertion asserts the reset net ``rb``."""
        an = self.an
        if is_const(rb) or an.cval(rb) is not None:
            return EMPTY
        if rb in self._net_roots:
            return self._net_roots[rb]
        self._net_roots[rb] = EMPTY            # cut loops
        leaves, _ = an.trace_tree(rb)
        select_only = an._sel_only.get(rb, EMPTY)
        out: Set[int] = set()
        for l in leaves:
            if l in select_only or l in an._static_bits:
                continue
            owner = self.nl.qbit.get(l)
            if owner is None:
                out.add(l)                     # port or black-box output
                continue
            s = owner[0]
            inner: Set[int] = set()
            for a in s.arst:
                inner |= self.net_roots(a)
            if l in an._resync and inner:
                out |= inner                   # a reset synchronizer passes its reset on
            else:
                out.add(l)                     # a register that generates a reset
                out |= inner
        res = frozenset(out)
        self._net_roots[rb] = res
        return res

    def roots(self, s: Seq) -> FrozenSet[int]:
        key = id(s)
        if key not in self._seq_roots:
            acc: Set[int] = set()
            for a in s.arst:
                acc |= self.net_roots(a)
            self._seq_roots[key] = frozenset(acc)
        return self._seq_roots[key]

    def name(self, roots) -> str:
        """Name a reset domain by its innermost resets.  A register that
        generates a reset is itself reset by something further out; that
        outer reset always comes with it and is left out of the name."""
        if not roots:
            return "<none>"
        implied: Set[int] = set()
        for r in roots:
            owner = self.nl.qbit.get(r)
            if owner is not None:
                implied |= self.roots(owner[0]) - {r}
        shown = [r for r in roots if r not in implied] or list(roots)
        return "|".join(sorted({self.an.sig(r)[0] for r in shown}))

    def _resolve(self, key: str, group: List[str]) -> List[Set[int]]:
        an = self.an
        resolved: List[Set[int]] = []
        for nm in group:
            bits = an._resolve_net(nm)
            if not bits:
                an.notes.append(f"{key}: '{nm}' not found in design")
                resolved.append(set())
                continue
            rs: Set[int] = set()
            for b in bits:
                if not is_const(b):
                    rs |= self.net_roots(b) or {b}
            resolved.append(rs)
        return resolved

    def _setup_order(self) -> None:
        for group in self.an.o.reset_order:
            resolved = self._resolve("reset_order", group)
            for i, first in enumerate(resolved):
                for later in resolved[i + 1:]:
                    for r in first:
                        self._implies[r] |= later
        for found in self._resolve("quiet_resets", list(self.an.o.quiet_resets)):
            self._quiet |= found
        for group in self.an.o.reset_groups:
            resolved = self._resolve("reset_groups", group)
            for i, first in enumerate(resolved):
                for j, other in enumerate(resolved):
                    if i != j:
                        for r in first:
                            self._implies[r] |= other

    def covered(self, r: int, dest_roots: FrozenSet[int]) -> str:
        """'same' if the destination is reset by ``r`` too, 'order' if a
        declared order says its reset is asserted whenever ``r`` is, else ''."""
        if r in dest_roots:
            return "same"
        if self._implies.get(r, EMPTY) & dest_roots:
            return "order"
        return ""

    # ------------------------------------------------------------ path graph

    def _build_successors(self) -> None:
        an = self.an
        succ: Dict[int, List[Tuple[Seq, int]]] = defaultdict(list)
        for s in self.nl.seqs:
            if not an.domain_of(s):
                continue
            for i in range(max(len(s.q), len(s.data))):
                for x in an.pin_cone(s, i):
                    succ[x].append((s, i))
        self._succ = succ

    def _nodes(self, s: Seq, i: int) -> List[int]:
        """Source bits that carry what position ``i`` of ``s`` stores."""
        if s.q:
            return [s.q[i]] if i < len(s.q) and not is_const(s.q[i]) else []
        if s.kind == "memwr" and s.mem:
            dom = self.an.domain_of(s)
            return [m for m in self.an._mem_src.get(s.mem, []) if self.an._src_dom.get(m) == dom]
        return []

    def _same_clock(self, x: int, s: Seq) -> bool:
        an = self.an
        dx, ds = an.src_domain(x), an.domain_of(s)
        return bool(dx) and bool(ds) and not an.is_async(dx, ds)

    def _synchronizer(self, s: Seq, i: int, hazards: List[int]) -> int:
        """Stages of a synchronizer starting at this position, 0 if none."""
        an = self.an
        if s.kind != "ff" or i >= len(s.q) or is_const(s.q[i]) or len(hazards) != 1:
            return 0
        stages = an.build_chain(s.q[i])
        if len(stages) < an.o.min_stages:
            return 0
        src = hazards[0]
        pins = an.pins(s, i)
        n = sum(an.npaths(p, src) if p >= 0 else (1 if p == src else 0) for p in pins)
        if n == 1 or (src >= 0 and an.monotone(pins, src)):
            return len(stages)
        return 0

    # ------------------------------------------------------------------- run

    def run(self) -> None:
        an = self.an
        nl = self.nl
        an._find_reset_synchronizers()
        self._setup_order()

        by_root: Dict[int, List[Seq]] = defaultdict(list)
        domains: Dict[FrozenSet[int], dict] = {}
        for s in nl.seqs:
            dom = an.domain_of(s)
            rs = self.roots(s)
            if not rs or not dom:
                continue
            e = domains.setdefault(rs, {"flops": 0, "clocks": set()})
            e["flops"] += max(1, len(s.q))
            e["clocks"] |= set(dom)
            for r in rs:
                by_root[r].append(s)
        for rs, e in domains.items():
            d = an.reset_domains.setdefault(self.name(rs), {"flops": 0, "clocks": set()})
            d["flops"] += e["flops"]
            d["clocks"] |= e["clocks"]
        for d in an.reset_domains.values():
            d["clocks"] = sorted(d["clocks"])

        # Nothing can cross if every resettable flop is held by every reset.
        active = [r for r in by_root if r not in self._quiet
                  and any(self.covered(r, rs) != "same" for rs in domains)]
        if not active:
            return
        self._build_successors()
        succ = self._succ

        direct: Dict[Tuple[str, str], dict] = {}
        safe: Dict[Tuple[str, str, str], dict] = {}
        indirect: Dict[Tuple[str, str], dict] = {}

        for r in sorted(active):
            sources: Set[int] = set()
            for s in by_root[r]:
                sources.update(q for q in s.q if not is_const(q))
            origin: Dict[int, Tuple[int, Seq, int]] = {}
            hazard_memo: Dict[Tuple[int, int], List[int]] = {}
            queue: deque = deque()
            for x in sorted(sources):
                for (t, i) in succ.get(x, ()):
                    if not self._same_clock(x, t):
                        continue
                    rt = self.roots(t)
                    how = self.covered(r, rt) if rt else ""
                    if how == "same":
                        continue
                    if how:
                        stages = 0
                    else:
                        hk = (id(t), i)
                        if hk not in hazard_memo:
                            hz = [h for h in an.pin_cone(t, i) if h in sources]
                            hazard_memo[hk] = [self._synchronizer(t, i, hz)]
                        stages = hazard_memo[hk][0]
                    if how == "order" or stages:
                        key = (an.sig(x)[0], an.sink_name(t, i)[0], how or "sync")
                        e = safe.setdefault(key, {"src": set(), "dst": set(), "roots": set(),
                                                  "rt": rt, "stages": stages})
                        e["src"].add(x)
                        e["dst"].update(self._nodes(t, i))
                        e["roots"].add(r)
                        continue
                    if rt:
                        key = (an.sig(x)[0], an.sink_name(t, i)[0])
                        e = direct.setdefault(key, {"src": set(), "dst": set(), "roots": set(),
                                                    "rt": rt, "seq": t, "x": x})
                        e["src"].add(x)
                        e["dst"].update(self._nodes(t, i))
                        e["roots"].add(r)
                        continue
                    for n in self._nodes(t, i):
                        if n not in origin:
                            origin[n] = (x, t, i)
                            queue.append(n)
            # corruption held in storage that has no reset: does it reach
            # logic that keeps running?
            while queue:
                n = queue.popleft()
                for (u, j) in succ.get(n, ()):
                    if not self._same_clock(n, u):
                        continue
                    ru = self.roots(u)
                    if ru:
                        if self.covered(r, ru):
                            continue
                        x, t, i = origin[n]
                        key = (an.sig(x)[0], an.sink_name(t, i)[0])
                        e = indirect.setdefault(key, {"src": set(), "mid": set(), "hit": set(),
                                                      "roots": set(), "seq": t, "x": x,
                                                      "first": u, "first_i": j})
                        e["src"].add(x)
                        e["mid"].update(self._nodes(t, i))
                        e["hit"].update(self._nodes(u, j))
                        e["roots"].add(r)
                        continue
                    for m in self._nodes(u, j):
                        if m not in origin:
                            origin[m] = origin[n]
                            queue.append(m)

        self._report(direct, safe, indirect)

    # ---------------------------------------------------------------- report

    def _report(self, direct, safe, indirect) -> None:
        from .analysis import Crossing, loc_of
        an = self.an

        def clock_of(s: Seq) -> str:
            return "|".join(sorted(an.domain_of(s) or ()))

        for (sname, dname_, how), e in sorted(safe.items()):
            src = an.describe(e["src"])
            dst = an.describe(e["dst"]) if e["dst"] else dname_
            if how == "order":
                detail = "destination reset is asserted with the source reset (declared)"
                status = "declared"
            else:
                detail = f"{e['stages']}-flop synchronizer"
                status = "synchronized"
            an.reset_crossings.append(Crossing(src, dst, self.name(e["roots"]), self.name(e["rt"]),
                                               max(len(e["src"]), len(e["dst"])), status, detail))

        for (sname, dname_), e in sorted(direct.items()):
            src = an.describe(e["src"])
            dst = an.describe(e["dst"]) if e["dst"] else dname_
            rs, rt = self.name(e["roots"]), self.name(e["rt"])
            clk = clock_of(e["seq"])
            an.reset_crossings.append(Crossing(src, dst, rs, rt, max(len(e["src"]), len(e["dst"])),
                                               "violation", "RDC-CROSS"))
            an._add("RDC-CROSS",
                    f"'{src}' is reset asynchronously by '{rs}' and feeds '{dst}' ({clk}), which "
                    f"is reset by '{rt}' and keeps running when '{rs}' asserts. '{src}' then "
                    f"changes at any moment of the clock cycle, so '{dst}' can go metastable or "
                    f"capture a value that never existed. Reset both from the same source, add "
                    f"a synchronizer or isolation on the path, or declare the order under "
                    f"reset_order if '{rt}' is always asserted together with '{rs}'.",
                    src=src, dst=dst, src_domain=rs, dst_domain=rt,
                    src_loc=an.src_loc(e["x"]), dst_loc=loc_of(e["seq"].cell.src),
                    sources=sorted({an.sig(b)[0] for b in e["src"]}))

        for (sname, mname), e in sorted(indirect.items()):
            src = an.describe(e["src"])
            mid = an.describe(e["mid"]) if e["mid"] else mname
            rs = self.name(e["roots"])
            hit = an.describe(e["hit"], limit=2) if e["hit"] else an.sink_name(e["first"], e["first_i"])[0]
            n = max(1, len(e["hit"]))
            clk = clock_of(e["seq"])
            an.reset_crossings.append(Crossing(src, mid, rs, "<none>",
                                               max(len(e["src"]), len(e["mid"])),
                                               "violation", "RDC-NORESET"))
            an._add("RDC-NORESET",
                    f"'{mid}' ({clk}) has no reset and takes its input from '{src}', which "
                    f"'{rs}' resets asynchronously. When '{rs}' asserts, '{mid}' can capture a "
                    f"corrupt value, and it reaches {n} storage bit(s) that '{rs}' does not "
                    f"reset, for example '{hit}'. Reset '{mid}' from '{rs}' as well, or block "
                    f"the path while '{rs}' is asserted.",
                    src=src, dst=mid, src_domain=rs, dst_domain="<none>",
                    src_loc=an.src_loc(e["x"]), dst_loc=loc_of(e["seq"].cell.src),
                    sources=sorted({an.sig(b)[0] for b in e["src"]}))
