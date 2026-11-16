"""Mutation benchmark: break known-good crossings and see if the checker notices.

A clean report on a clean design says little about a checker; it must also
fail when the design is wrong.  This script takes a netlist that passes,
applies one small, realistic fault at a time, and re-runs the analysis:

  bypass      the synchronizer's output is taken from its first flop
  remove      the synchronizer is skipped and the raw signal is used
  logic       combinational logic from the source domain is put in front of
              the synchronizer
  binary      a Gray-coded register is loaded with its binary counter instead
  reset       a reset synchronizer is skipped
  rstsplit    one register is moved onto a reset of its own, so its
              neighbours in the same clock no longer share its reset
  softrst     one register gets an extra reset combined into its own, as a
              block-level soft reset would be

A mutant counts as detected when the report gains an error that the original
did not have.  Mutants that cannot change behaviour seen by any flop (for
example a synchronizer whose output only drives a port) are not generated.

    python bench/mutate.py netlist.json [--top NAME] [--list]
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Set, Tuple

from clockcross.analysis import Analyzer, Options, analyze
from clockcross.netlist import Netlist, is_const
from clockcross.rdc import ResetAnalysis


@dataclass
class Mutant:
    kind: str
    target: str
    apply: Callable[[dict], None]
    expect: Tuple[str, ...]


def _module(data: dict, top: str) -> dict:
    return data["modules"][top]


def _replace_loads(mod: dict, old: int, new, skip_cells: Set[str] = frozenset()) -> int:
    """Rewire everything that reads bit ``old`` to read ``new`` instead."""
    n = 0
    for cname, cell in mod["cells"].items():
        if cname in skip_cells:
            continue
        dirs = cell.get("port_directions", {})
        for port, bits in cell["connections"].items():
            if dirs.get(port) != "input":
                continue
            for i, b in enumerate(bits):
                if b == old:
                    bits[i] = new
                    n += 1
    for port in mod.get("ports", {}).values():
        if port.get("direction") == "output":
            for i, b in enumerate(port["bits"]):
                if b == old:
                    port["bits"][i] = new
                    n += 1
    return n


def _max_bit(mod: dict) -> int:
    m = 1
    for cell in mod["cells"].values():
        for bits in cell["connections"].values():
            for b in bits:
                if isinstance(b, int):
                    m = max(m, b)
    for port in mod.get("ports", {}).values():
        for b in port["bits"]:
            if isinstance(b, int):
                m = max(m, b)
    for net in mod.get("netnames", {}).values():
        for b in net["bits"]:
            if isinstance(b, int):
                m = max(m, b)
    return m


def _has_storage_load(a: Analyzer, bit: int) -> bool:
    """True if some flop or memory other than the chain itself samples ``bit``."""
    for ep in a.fwd_endpoints(bit, limit=8):
        if ep[0] in ("seq", "memwr", "memrd", "mem"):
            return True
    return False


def find_mutants(data: dict, top: str, opts: Optional[Options] = None) -> List[Mutant]:
    nl = Netlist(data, top)
    a = Analyzer(nl, opts or Options())
    a.run()
    out: List[Mutant] = []

    seen_src: Set[int] = set()
    for head, ch in sorted(a.chains.items()):
        name = a.nl.bit_name(head)
        tail = ch.tail
        head_cell = nl.qbit[head][0].cell.name
        stage_cells = {nl.qbit[q][0].cell.name for q in ch.stages}
        if not _has_storage_load(a, tail):
            continue

        def bypass(d, tail=tail, head=head, cells=stage_cells):
            _replace_loads(_module(d, top), tail, head, cells)
        # a first stage that is itself a qualified capture is safe to read
        if not ch.qualified:
            out.append(Mutant("bypass", name, bypass, ("CDC-UNSYNC", "CDC-GLITCH", "CDC-BUS")))

        if ch.src >= 0:
            def remove(d, tail=tail, src=ch.src, cells=stage_cells):
                _replace_loads(_module(d, top), tail, src, cells)
            out.append(Mutant("remove", name, remove, ("CDC-UNSYNC", "CDC-GLITCH", "CDC-BUS")))

        # logic in front: AND the crossing signal with another source-domain flop
        if ch.src in nl.qbit and ch.src not in seen_src:
            seen_src.add(ch.src)
            other = None
            for q, (s, i) in nl.qbit.items():
                if q != ch.src and s.kind == "ff" and a.domain_of(s) == ch.src_dom:
                    other = q
                    break
            if other is not None:
                def logic(d, head_cell=head_cell, src=ch.src, other=other):
                    mod = _module(d, top)
                    nb = _max_bit(mod) + 1
                    mod["cells"]["$mutant$and"] = {
                        "hide_name": 1, "type": "$and",
                        "parameters": {"A_SIGNED": "0", "A_WIDTH": "1", "B_SIGNED": "0",
                                       "B_WIDTH": "1", "Y_WIDTH": "1"},
                        "attributes": {},
                        "port_directions": {"A": "input", "B": "input", "Y": "output"},
                        "connections": {"A": [src], "B": [other], "Y": [nb]},
                    }
                    # every reader of the signal now sees the gated version
                    _replace_loads(mod, src, nb, {"$mutant$and"})
                out.append(Mutant("logic", name, logic, ("CDC-GLITCH", "CDC-UNSYNC")))

    # binary instead of Gray: only where the Gray property is what makes it safe
    gray_regs: Dict[str, int] = {}
    for ch in a.chains.values():
        if ch.src in nl.qbit and a.gray_evidence(ch.src):
            gray_regs.setdefault(nl.qbit[ch.src][0].cell.name, ch.src)
    for cname, bit in sorted(gray_regs.items()):
        reg = nl.qbit[bit][0]
        n = len(reg.q)
        leaves: Set[int] = set()
        for i in range(n):
            leaves |= a.pin_cone(reg, i)
        partner = None
        for b in sorted(leaves):
            o = nl.qbit.get(b)
            if o and o[0] is not reg and o[0].kind == "ff" and len(o[0].q) >= n \
                    and a.domain_of(o[0]) == a.domain_of(reg):
                partner = o[0]
                break
        if partner is None:
            continue

        def binary(d, cname=cname, pname=partner.cell.name, n=n):
            mod = _module(d, top)
            mod["cells"][cname]["connections"]["D"] = list(
                mod["cells"][pname]["connections"]["D"][:n])
        out.append(Mutant("binary", a.sig(bit)[0], binary, ("CDC-BUS",)))

    # reset synchronizers: feed the raw reset to the flops behind them
    a2 = a
    resync_tails: Set[int] = set()
    for s in nl.seqs:
        if s.kind != "ff" or not s.arst:
            continue
        for i, q in enumerate(s.q):
            if is_const(q) or not s.data[i] or any(a2.cval(b) is None for b in s.data[i]):
                continue
            stages = a2.build_chain(q)
            if len(stages) < a2.o.min_stages:
                continue
            raw = [b for b in s.arst if not is_const(b)]
            if not raw:
                continue
            leaves, _ = a2.trace_tree(raw[0])
            crossing = [l for l in leaves if l in nl.qbit
                        and a2.is_async(a2.domain_of(nl.qbit[l][0]), a2.domain_of(s))]
            if not crossing or stages[-1] in resync_tails:
                continue
            resync_tails.add(stages[-1])
            cells = {nl.qbit[x][0].cell.name for x in stages}

            def reset(d, tail=stages[-1], raw=raw[0], cells=cells):
                _replace_loads(_module(d, top), tail, raw, cells)
            out.append(Mutant("reset", a2.nl.bit_name(stages[-1]), reset,
                              ("RST-CROSS", "CDC-UNSYNC", "CDC-GLITCH")))
    out += _reset_domain_mutants(a, top)
    return out


def _chained(a: Analyzer, s) -> bool:
    """True if a bit of this register sits in a plain register-to-register
    chain.  Such a chain filters metastability, so splitting its reset is
    not a fault the checker is expected to report."""
    for q in s.q:
        if is_const(q):
            continue
        if len(a.build_chain(q)) >= a.o.min_stages:
            return True
    return False


def _reset_domain_mutants(a: Analyzer, top: str) -> List[Mutant]:
    nl = a.nl
    ra = ResetAnalysis(a)
    a._find_reset_synchronizers()
    ra._build_successors()
    out: List[Mutant] = []
    for s in nl.seqs:
        conns = s.cell.conns
        pin = "ARST" if "ARST" in conns else "ALOAD" if "ALOAD" in conns else None
        if s.kind != "ff" or pin is None or not a.domain_of(s):
            continue
        rs = ra.roots(s)
        if not rs or any(q in a._resync for q in s.q if not is_const(q)):
            continue
        feeders = loads = False
        for i, q in enumerate(s.q):
            if is_const(q):
                continue
            for x in a.pin_cone(s, i):
                o = nl.qbit.get(x)
                if o and o[0] is not s and ra._same_clock(x, s) and ra.roots(o[0]) & rs                         and not _chained(a, s):
                    feeders = True
            for (u, j) in ra._succ.get(q, ()):
                if u is not s and ra._same_clock(q, u) and ra.roots(u) & rs                         and not _chained(a, u):
                    loads = True
        name = a.sig(next(q for q in s.q if not is_const(q)))[0]
        cname = s.cell.name

        def split(d, cname=cname, pin=pin):
            mod = _module(d, top)
            nb = _max_bit(mod) + 1
            mod["ports"]["mutant_rst"] = {"direction": "input", "bits": [nb]}
            mod["netnames"]["mutant_rst"] = {"hide_name": 0, "bits": [nb], "attributes": {}}
            c = mod["cells"][cname]["connections"]
            c[pin] = [nb] * len(c[pin])

        def soft(d, cname=cname, pin=pin):
            mod = _module(d, top)
            nb = _max_bit(mod) + 1
            mod["ports"]["mutant_rst"] = {"direction": "input", "bits": [nb]}
            mod["netnames"]["mutant_rst"] = {"hide_name": 0, "bits": [nb], "attributes": {}}
            c = mod["cells"][cname]["connections"]
            mod["cells"]["$mutant$rst"] = {
                "hide_name": 1, "type": "$and",
                "parameters": {"A_SIGNED": "0", "A_WIDTH": "1", "B_SIGNED": "0",
                               "B_WIDTH": "1", "Y_WIDTH": "1"},
                "attributes": {},
                "port_directions": {"A": "input", "B": "input", "Y": "output"},
                "connections": {"A": [c[pin][0]], "B": [nb], "Y": [nb + 1]},
            }
            c[pin] = [nb + 1] * len(c[pin])

        if feeders or loads:
            out.append(Mutant("rstsplit", name, split, ("RDC-CROSS",)))
        if loads:
            out.append(Mutant("softrst", name, soft, ("RDC-CROSS",)))
    return out


def error_ids(data: dict, top: str, opts: Optional[Options]) -> Set[str]:
    res = analyze(Netlist(data, top), copy.deepcopy(opts) if opts else Options())
    return {f"{f.rule}:{f.dst}" for f in res.findings if f.severity == "error"}


def run(data: dict, top: str, opts: Optional[Options] = None) -> dict:
    base = error_ids(data, top, opts)
    mutants = find_mutants(copy.deepcopy(data), top, copy.deepcopy(opts) if opts else None)
    rows = []
    for m in mutants:
        d = copy.deepcopy(data)
        m.apply(d)
        try:
            new = error_ids(d, top, opts) - base
            hit = sorted({x.split(":")[0] for x in new if x.split(":")[0] in m.expect})
            rows.append({"kind": m.kind, "target": m.target, "detected": bool(hit), "rules": hit})
        except Exception as e:                      # a crash is a miss, and a bug
            rows.append({"kind": m.kind, "target": m.target, "detected": False,
                         "rules": [], "error": f"{type(e).__name__}: {e}"})
    return {"top": top, "baseline_errors": len(base), "mutants": rows}


def summarize(result: dict) -> Dict[str, Tuple[int, int]]:
    out: Dict[str, List[int]] = {}
    for r in result["mutants"]:
        e = out.setdefault(r["kind"], [0, 0])
        e[1] += 1
        e[0] += 1 if r["detected"] else 0
    return {k: (v[0], v[1]) for k, v in out.items()}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("netlist")
    ap.add_argument("--top")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    with open(args.netlist, encoding="utf-8") as fh:
        data = json.load(fh)
    top = args.top or Netlist(data).top
    result = run(data, top)
    if args.json:
        print(json.dumps(result, indent=2))
        return 0
    missed = [r for r in result["mutants"] if not r["detected"]]
    for kind, (hit, total) in sorted(summarize(result).items()):
        print(f"{kind:<8} {hit}/{total} detected")
    for r in missed:
        print(f"  MISSED {r['kind']} at {r['target']} {r.get('error', '')}")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
