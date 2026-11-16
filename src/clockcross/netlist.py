"""Bit-level view of a flattened Yosys JSON netlist.

Yosys numbers every signal bit with an integer; constants appear as the
strings "0", "1", "x" and "z".  This module turns the JSON into:

* ``driver``  - which cell output drives a bit
* ``loads``   - which cell inputs read a bit
* ``seqs``    - storage elements (flops, latches, memory ports) in one shape
* ``deps`` / ``rdeps`` - per-bit combinational dependencies, exact for
  bitwise cells and conservative (every input affects every output) otherwise
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple, Union

Bit = Union[int, str]


class NetlistError(Exception):
    pass


def is_const(b: Bit) -> bool:
    return isinstance(b, str)


def _param_int(v, default: int = 0) -> int:
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        s = v.strip()
        if s and all(c in "01xz" for c in s):
            return int(s.replace("x", "0").replace("z", "0"), 2)
        try:
            return int(s)
        except ValueError:
            return default
    return default


@dataclass
class Cell:
    name: str
    type: str
    params: dict
    conns: Dict[str, List[Bit]]
    dirs: Dict[str, str]
    attrs: dict

    def p(self, key: str, default: int = 0) -> int:
        return _param_int(self.params.get(key), default)

    @property
    def src(self) -> str:
        s = self.attrs.get("src", "")
        return s.split("|")[0] if s else ""

    def inputs(self) -> Iterable[Tuple[str, List[Bit]]]:
        for port, bits in self.conns.items():
            if self.dirs.get(port) == "input":
                yield port, bits

    def outputs(self) -> Iterable[Tuple[str, List[Bit]]]:
        for port, bits in self.conns.items():
            if self.dirs.get(port) == "output":
                yield port, bits


@dataclass
class Seq:
    """One storage element, word level.

    ``q`` may be empty for a memory write port, which only receives data.
    ``data`` holds the bits sampled into position i (D, or address/data of a
    memory port); ``ctrl`` holds synchronous control bits that affect every
    position (enable, synchronous reset); ``en`` is the subset of ``ctrl``
    that only gates the capture; ``arst`` holds asynchronous control bits.
    """
    cell: Cell
    kind: str                      # ff | latch | memrd | memwr
    clk: Optional[Bit]
    clk_neg: bool
    q: List[Bit]
    data: List[List[Bit]]          # per position: bits feeding that position
    ctrl: List[Bit] = field(default_factory=list)
    en: List[Bit] = field(default_factory=list)
    per_bit_en: Optional[List[Bit]] = None
    arst: List[Bit] = field(default_factory=list)
    mem: Optional[str] = None
    width: int = 0

    @property
    def name(self) -> str:
        return self.cell.name


# Cells with no effect on the checked behaviour (formal, debug, timing info).
IGNORED = {
    "$assert", "$assume", "$cover", "$live", "$fair", "$check", "$print",
    "$scopeinfo", "$specify2", "$specify3", "$specrule", "$meminit",
    "$meminit_v2", "$input_port", "$output_port", "$connect", "$get_tag",
    "$set_tag", "$overwrite_tag", "$original_tag", "$future_ff",
}
# Cells whose outputs are free values, not functions of their inputs.
FREE = {"$anyconst", "$anyseq", "$allconst", "$allseq", "$initstate", "$anyinit"}

BUF = {"$pos", "$buf", "$_BUF_"}
INV = {"$not", "$_NOT_"}
BITWISE1 = BUF | INV
BITWISE2 = {"$and", "$or", "$xor", "$xnor"}

WORD_FF = {
    "$dff", "$dffe", "$adff", "$adffe", "$sdff", "$sdffe", "$sdffce",
    "$dffsr", "$dffsre", "$aldff", "$aldffe", "$ff",
}
WORD_LATCH = {"$dlatch", "$adlatch", "$dlatchsr", "$sr"}

_GATE_FF = re.compile(
    r"^\$_(DFF|DFFE|SDFF|SDFFE|SDFFCE|DFFSR|DFFSRE|ALDFF|ALDFFE|DLATCH|DLATCHSR|SR|FF)_([PN01]*)_$"
)


def cell_kind(c: Cell) -> str:
    t = c.type
    if t in WORD_FF:
        return "ff"
    if t in WORD_LATCH:
        return "latch"
    if t in ("$memrd", "$memrd_v2"):
        return "memrd"
    if t in ("$memwr", "$memwr_v2"):
        return "memwr"
    if t in ("$mem", "$mem_v2"):
        return "mem"
    if t in IGNORED:
        return "ignore"
    if t in FREE:
        return "free"
    m = _GATE_FF.match(t)
    if m:
        return "latch" if m.group(1) in ("DLATCH", "DLATCHSR", "SR") else "ff"
    if t.startswith("$"):
        return "comb"
    return "blackbox"


class Netlist:
    def __init__(self, data: dict, top: Optional[str] = None):
        mods = data.get("modules") or {}
        if not mods:
            raise NetlistError("netlist has no modules")
        if top is None:
            tops = [n for n, m in mods.items()
                    if _param_int(m.get("attributes", {}).get("top", 0)) == 1]
            if len(tops) == 1:
                top = tops[0]
            elif len(mods) == 1:
                top = next(iter(mods))
            else:
                raise NetlistError(
                    "several modules in netlist and none is marked top; pass --top")
        if top not in mods:
            raise NetlistError(f"top module '{top}' not found in netlist")
        self.top = top
        mod = mods[top]
        self._all_modules = mods

        self.cells: Dict[str, Cell] = {}
        self.driver: Dict[int, Tuple[Cell, str, int]] = {}
        self.loads: Dict[int, List[Tuple[Cell, str, int]]] = {}
        self.pi: Dict[int, Tuple[str, int, int]] = {}      # bit -> (port, idx, width)
        self.po: Dict[int, List[Tuple[str, int, int]]] = {}
        self.ports: Dict[str, Tuple[str, List[Bit]]] = {}
        self.seqs: List[Seq] = []
        self.blackboxes: List[Cell] = []
        self.notes: List[str] = []
        self.mem_writers: Dict[str, List[Seq]] = {}
        self._names: Dict[int, List[Tuple[str, int, int, str]]] = {}
        self._netbits: Dict[str, List[Bit]] = {}
        self._netsrc: Dict[str, str] = {}

        for pname, p in (mod.get("ports") or {}).items():
            bits = list(p.get("bits", []))
            d = p.get("direction", "input")
            self.ports[pname] = (d, bits)
            for i, b in enumerate(bits):
                if is_const(b):
                    continue
                if d in ("input", "inout"):
                    self.pi.setdefault(b, (pname, i, len(bits)))
                if d in ("output", "inout"):
                    self.po.setdefault(b, []).append((pname, i, len(bits)))

        for nname, n in (mod.get("netnames") or {}).items():
            bits = n.get("bits", [])
            hidden = bool(n.get("hide_name", 0)) or nname.startswith("$")
            src = (n.get("attributes") or {}).get("src", "").split("|")[0]
            self._netbits[nname] = list(bits)
            self._netsrc[nname] = src
            if hidden:
                continue
            w = len(bits)
            for i, b in enumerate(bits):
                if not is_const(b):
                    self._names.setdefault(b, []).append((nname, i, w, src))

        for cname, c in (mod.get("cells") or {}).items():
            cell = Cell(
                name=cname, type=c.get("type", ""), params=c.get("parameters") or {},
                conns={k: list(v) for k, v in (c.get("connections") or {}).items()},
                dirs=dict(c.get("port_directions") or {}), attrs=c.get("attributes") or {},
            )
            self.cells[cname] = cell

        self._infer_blackbox_dirs()
        for cell in self.cells.values():
            kind = cell_kind(cell)
            if kind == "ignore":
                continue
            for port, bits in cell.conns.items():
                d = cell.dirs.get(port)
                for i, b in enumerate(bits):
                    if is_const(b):
                        continue
                    if d == "output":
                        self.driver.setdefault(b, (cell, port, i))
                    elif d == "input":
                        self.loads.setdefault(b, []).append((cell, port, i))
            if kind == "blackbox":
                self.blackboxes.append(cell)

        self._build_seqs()
        self._seq_of_cell = {s.cell.name: s for s in self.seqs if s.kind in ("ff", "latch")}
        self.qbit: Dict[int, Tuple[Seq, int]] = {}
        for s in self.seqs:
            for i, b in enumerate(s.q):
                if not is_const(b):
                    self.qbit.setdefault(b, (s, i))

    # ------------------------------------------------------------------ setup

    def _infer_blackbox_dirs(self) -> None:
        """Give directions to ports of cells Yosys knows nothing about.

        If the module definition is present (e.g. a blackbox stub) use it;
        otherwise a port whose bits all have another driver must be an input,
        and the remaining ports are assumed to be outputs.
        """
        driven = set()
        for cell in self.cells.values():
            for port, bits in cell.conns.items():
                if cell.dirs.get(port) == "output":
                    driven.update(b for b in bits if not is_const(b))
        for _, (d, bits) in self.ports.items():
            if d in ("input", "inout"):
                driven.update(b for b in bits if not is_const(b))
        for cell in self.cells.values():
            if cell_kind(cell) != "blackbox":
                continue
            definition = self._all_modules.get(cell.type)
            for port, bits in cell.conns.items():
                if port in cell.dirs:
                    continue
                if definition and port in (definition.get("ports") or {}):
                    cell.dirs[port] = definition["ports"][port].get("direction", "input")
                    if cell.dirs[port] == "inout":
                        cell.dirs[port] = "output"
                    continue
                real = [b for b in bits if not is_const(b)]
                if not real or all(b in driven for b in real):
                    cell.dirs[port] = "input"
                else:
                    cell.dirs[port] = "output"

    def _build_seqs(self) -> None:
        for cell in self.cells.values():
            kind = cell_kind(cell)
            if kind == "ff" or kind == "latch":
                s = self._seq_from_ff(cell, kind)
                if s:
                    self.seqs.append(s)
            elif kind == "memrd":
                self._seq_from_memrd(cell)
            elif kind == "memwr":
                self._seq_from_memwr(cell)
            elif kind == "mem":
                self._seqs_from_mem(cell)
        for s in self.seqs:
            if s.kind == "memwr" and s.mem is not None:
                self.mem_writers.setdefault(s.mem, []).append(s)

    def _seq_from_ff(self, cell: Cell, kind: str) -> Optional[Seq]:
        c = cell.conns
        m = _GATE_FF.match(cell.type)
        if m:
            base, pol = m.group(1), m.group(2)
            q = c.get("Q", [])
            d = c.get("D", [])
            clk = (c.get("C") or c.get("E") or [None])[0] if kind == "ff" else (c.get("E") or [None])[0]
            if base in ("FF",):
                clk = None
            clk_neg = bool(pol) and pol[0] == "N" and base != "SR"
            ctrl, en, arst = [], [], []
            if kind == "ff":
                if base in ("DFFE", "SDFFE", "SDFFCE", "DFFSRE", "ALDFFE"):
                    en = list(c.get("E", []))
                else:
                    en = []
                if base.startswith("SDFF"):
                    ctrl += list(c.get("R", []))
                else:
                    arst += list(c.get("R", [])) + list(c.get("S", []))
                arst += list(c.get("L", []))
                ctrl += en
                data = [[b] for b in d]
                if "AD" in c:
                    for i, b in enumerate(c["AD"]):
                        if i < len(data):
                            data[i].append(b)
            else:
                arst += list(c.get("R", [])) + list(c.get("S", []))
                data = [[b] for b in d] if d else [[] for _ in q]
            return Seq(cell, kind, clk, clk_neg, list(q), data, ctrl, en, None, arst, None, len(q))

        t = cell.type
        q = list(c.get("Q", []))
        w = len(q)
        d = list(c.get("D", []))
        data = [[d[i]] if i < len(d) else [] for i in range(w)]
        ctrl: List[Bit] = []
        en: List[Bit] = []
        arst: List[Bit] = []
        if kind == "ff":
            clk = (c.get("CLK") or [None])[0]
            clk_neg = cell.p("CLK_POLARITY", 1) == 0
            if t == "$ff":
                clk = None
            if "EN" in c:
                en = list(c["EN"])
                ctrl += en
            if "SRST" in c:
                ctrl += list(c["SRST"])
            for port in ("ARST", "ALOAD"):
                arst += list(c.get(port, []))
            for port in ("SET", "CLR"):
                arst += list(c.get(port, []))
            if "AD" in c:
                for i, b in enumerate(c["AD"]):
                    if i < w:
                        data[i].append(b)
        else:
            clk = (c.get("EN") or [None])[0]
            clk_neg = cell.p("EN_POLARITY", 1) == 0
            for port in ("ARST", "SET", "CLR"):
                arst += list(c.get(port, []))
        return Seq(cell, kind, clk, clk_neg, q, data, ctrl, en, None, arst, None, w)

    def _seq_from_memrd(self, cell: Cell) -> None:
        c = cell.conns
        memid = str(cell.params.get("MEMID", "")).strip()
        if cell.p("CLK_ENABLE", 0):
            dbits = list(c.get("DATA", []))
            addr = list(c.get("ADDR", []))
            ctrl = list(c.get("EN", [])) + list(c.get("SRST", []))
            s = Seq(cell, "memrd", (c.get("CLK") or [None])[0], cell.p("CLK_POLARITY", 1) == 0,
                    dbits, [list(addr) for _ in dbits], ctrl, list(c.get("EN", [])), None,
                    list(c.get("ARST", [])), memid, len(dbits))
            self.seqs.append(s)
        # asynchronous read ports are combinational: handled in deps()

    def _seq_from_memwr(self, cell: Cell) -> None:
        c = cell.conns
        memid = str(cell.params.get("MEMID", "")).strip()
        dbits = list(c.get("DATA", []))
        addr = list(c.get("ADDR", []))
        enb = list(c.get("EN", []))
        clk = (c.get("CLK") or [None])[0] if cell.p("CLK_ENABLE", 1) else None
        data = [[dbits[i]] + addr for i in range(len(dbits))]
        per_bit = enb if len(enb) == len(dbits) else None
        ctrl = [] if per_bit else enb
        s = Seq(cell, "memwr", clk, cell.p("CLK_POLARITY", 1) == 0, [], data, ctrl,
                [] if per_bit else enb, per_bit, [], memid, len(dbits))
        self.seqs.append(s)

    def _seqs_from_mem(self, cell: Cell) -> None:
        """Split a packed $mem/$mem_v2 cell into per-port elements."""
        c = cell.conns
        memid = str(cell.params.get("MEMID", cell.name)).strip()
        width = cell.p("WIDTH", 1)
        abits = cell.p("ABITS", 1)
        nrd = cell.p("RD_PORTS", 0)
        nwr = cell.p("WR_PORTS", 0)
        rd_clk_en = cell.p("RD_CLK_ENABLE", 0)
        rd_clk_pol = cell.p("RD_CLK_POLARITY", 0)
        wr_clk_en = cell.p("WR_CLK_ENABLE", 0)
        wr_clk_pol = cell.p("WR_CLK_POLARITY", 0)
        self._packed_mem_async = getattr(self, "_packed_mem_async", {})
        for k in range(nwr):
            data = c.get("WR_DATA", [])[k * width:(k + 1) * width]
            addr = c.get("WR_ADDR", [])[k * abits:(k + 1) * abits]
            enb = c.get("WR_EN", [])[k * width:(k + 1) * width]
            clk = c.get("WR_CLK", [None] * nwr)[k] if (wr_clk_en >> k) & 1 else None
            s = Seq(cell, "memwr", clk, not ((wr_clk_pol >> k) & 1), [],
                    [[data[i]] + list(addr) for i in range(len(data))], [], [],
                    list(enb) if len(enb) == len(data) else None, [], memid, len(data))
            self.seqs.append(s)
        for k in range(nrd):
            data = c.get("RD_DATA", [])[k * width:(k + 1) * width]
            addr = c.get("RD_ADDR", [])[k * abits:(k + 1) * abits]
            if (rd_clk_en >> k) & 1:
                enb = c.get("RD_EN", [])[k:k + 1]
                srst = c.get("RD_SRST", [])[k:k + 1]
                arst = c.get("RD_ARST", [])[k:k + 1]
                s = Seq(cell, "memrd", c.get("RD_CLK", [None] * nrd)[k],
                        not ((rd_clk_pol >> k) & 1), list(data),
                        [list(addr) for _ in data], list(enb) + list(srst), list(enb),
                        None, list(arst), memid, len(data))
                self.seqs.append(s)
            else:
                for b in data:
                    if not is_const(b):
                        self._packed_mem_async[b] = (memid, list(addr))

    # --------------------------------------------------------------- lookups

    def seq_of(self, cell: Cell) -> Optional[Seq]:
        return self._seq_of_cell.get(cell.name)

    def net_bits(self, name: str) -> Optional[List[Bit]]:
        """Bits of a net given its (possibly hierarchical) name."""
        for cand in (name, "\\" + name, name.replace("/", ".")):
            if cand in self._netbits:
                return self._netbits[cand]
        return None

    def net_names(self) -> Iterable[str]:
        return self._netbits.keys()

    def bit_name(self, b: Bit, prefer_file: str = "") -> str:
        if is_const(b):
            return f"1'b{b}"
        if b < 0:
            return f"<mem {-b}>"
        if b in self.pi:
            n, i, w = self.pi[b]
            return n if w == 1 else f"{n}[{i}]"
        cands = self._names.get(b)
        if not cands:
            drv = self.driver.get(b)
            if drv:
                return f"{drv[0].name}.{drv[1]}[{drv[2]}]"
            return f"<bit {b}>"
        n, i, w, _ = self._pick_name(cands, prefer_file)
        return n if w == 1 else f"{n}[{i}]"

    def bit_signal(self, b: Bit, prefer_file: str = "", hint: str = "") -> Tuple[str, int, int]:
        """(signal name, bit index, signal width) for a bit."""
        if is_const(b):
            return (f"1'b{b}", 0, 1)
        if b in self.pi:
            return self.pi[b]
        cands = self._names.get(b)
        if not cands:
            drv = self.driver.get(b)
            if drv:
                return (f"{drv[0].name}.{drv[1]}", drv[2], len(drv[0].conns[drv[1]]))
            return (f"<bit {b}>", 0, 1)
        if hint:
            for c in cands:
                if c[0] == hint:
                    return c[:3]
        return self._pick_name(cands, prefer_file)[:3]

    @staticmethod
    def _pick_name(cands, prefer_file: str):
        def key(c):
            name, _, _, src = c
            same_file = 0 if (prefer_file and src.split(":")[0] == prefer_file) else 1
            return (same_file, -name.count("."), len(name), name)
        return min(cands, key=key)

    def net_src(self, name: str) -> str:
        return self._netsrc.get(name, "")

    # ---------------------------------------------------- combinational deps

    def deps(self, cell: Cell, port: str, idx: int) -> List[Bit]:
        """Input bits that output bit ``port[idx]`` of a combinational cell
        depends on.  Constants are included; callers filter them."""
        t = cell.type
        c = cell.conns
        if t in BITWISE1:
            a = c.get("A", [])
            return [_ext(a, idx, cell.p("A_SIGNED"))]
        if t in BITWISE2:
            return [_ext(c.get("A", []), idx, cell.p("A_SIGNED")),
                    _ext(c.get("B", []), idx, cell.p("B_SIGNED"))]
        if t == "$mux":
            return [c["A"][idx], c["B"][idx], c["S"][0]]
        if t == "$bwmux":
            return [c["A"][idx], c["B"][idx], c["S"][idx]]
        if t == "$pmux":
            w = len(c["A"])
            out = [c["A"][idx]]
            for k in range(len(c["S"])):
                out.append(c["B"][k * w + idx])
            return out + list(c["S"])
        if t == "$tribuf":
            return [c["A"][idx]] + list(c.get("EN", []))
        if t in ("$memrd", "$memrd_v2"):
            return list(c.get("ADDR", []))
        if t in ("$mem", "$mem_v2"):
            b = c[port][idx]
            info = getattr(self, "_packed_mem_async", {}).get(b)
            return list(info[1]) if info else []
        out: List[Bit] = []
        for p, bits in cell.inputs():
            out.extend(bits)
        return out

    def rdeps(self, cell: Cell, port: str, idx: int) -> List[int]:
        """Output bits of a combinational cell affected by input ``port[idx]``."""
        t = cell.type
        c = cell.conns
        res: List[Bit] = []
        if t in BITWISE1 or t in BITWISE2:
            y = c.get("Y", [])
            src = c.get(port, [])
            if idx < len(y):
                res.append(y[idx])
            if idx == len(src) - 1 and cell.p(port + "_SIGNED"):
                res.extend(y[idx + 1:])
        elif t == "$mux":
            res = list(c["Y"]) if port == "S" else [c["Y"][idx]]
        elif t == "$bwmux":
            res = [c["Y"][idx]]
        elif t == "$pmux":
            w = len(c["A"])
            res = list(c["Y"]) if port == "S" else [c["Y"][idx % w]]
        elif t == "$tribuf":
            res = list(c["Y"]) if port == "EN" else [c["Y"][idx]]
        else:
            for p, bits in cell.outputs():
                res.extend(bits)
        return [b for b in res if not is_const(b)]

    def async_mem_read(self, b: int) -> Optional[str]:
        """Memory id if ``b`` is the data output of an asynchronous read port."""
        drv = self.driver.get(b)
        if not drv:
            return None
        cell = drv[0]
        if cell.type in ("$memrd", "$memrd_v2") and not cell.p("CLK_ENABLE", 0):
            return str(cell.params.get("MEMID", "")).strip()
        if cell.type in ("$mem", "$mem_v2"):
            info = getattr(self, "_packed_mem_async", {}).get(b)
            return info[0] if info else None
        return None


def _ext(bits: List[Bit], idx: int, signed: int) -> Bit:
    if idx < len(bits):
        return bits[idx]
    if signed and bits:
        return bits[-1]
    return "0"


def load(path: str, top: Optional[str] = None) -> Netlist:
    with open(path, "r", encoding="utf-8") as f:
        return Netlist(json.load(f), top)
