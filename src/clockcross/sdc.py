"""Reads the part of an SDC constraint file that matters for crossings.

Understood: create_clock, create_generated_clock, set_clock_groups,
set_false_path between clocks, set_input_delay, set_case_analysis, and
plain ``set`` variables.  Every other command is skipped.

SDC treats all clocks as related unless told otherwise, so when a file is
given, two constrained clocks are asynchronous only if set_clock_groups or
a clock-to-clock set_false_path separates them.  Clocks found in the design
but missing from the file stay asynchronous to everything.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Optional, Set, Tuple


class SdcError(Exception):
    pass


# Longest value a variable substitution may produce: `set a $a$a` doubles a
# value per line, so a few lines could otherwise fill memory.
MAX_VALUE = 64 * 1024


@dataclass
class Sdc:
    clocks: Dict[str, str] = field(default_factory=dict)      # name -> net ('' = virtual)
    async_pairs: Set[FrozenSet[str]] = field(default_factory=set)
    exclusive_pairs: Set[FrozenSet[str]] = field(default_factory=set)
    inputs: Dict[str, str] = field(default_factory=dict)
    constants: Dict[str, int] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)


@dataclass
class _Obj:
    """Result of a [get_*] query."""
    kind: str
    names: List[str]


def _split_commands(text: str) -> List[Tuple[int, str]]:
    """Split into commands on newlines and ';' outside braces/brackets/quotes."""
    out: List[Tuple[int, str]] = []
    buf: List[str] = []
    blank = True                        # buf holds only whitespace so far
    depth_brace = depth_bracket = 0
    in_quote = False
    line = start = 1
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            if text[i + 1] == "\n":
                buf.append(" ")
                line += 1
                i += 2
                continue
            if text[i + 1] == "\r" and text[i + 2:i + 3] == "\n":
                buf.append(" ")
                line += 1
                i += 3
                continue
            buf.append(text[i:i + 2])
            blank = False
            i += 2
            continue
        if c == "#" and not in_quote and depth_brace == 0 and blank:
            while i < n and text[i] != "\n":
                i += 1
            continue
        if c == '"' and depth_brace == 0:
            in_quote = not in_quote
        elif not in_quote:
            if c == "{":
                depth_brace += 1
            elif c == "}":
                depth_brace = max(0, depth_brace - 1)
            elif c == "[" and depth_brace == 0:
                depth_bracket += 1
            elif c == "]" and depth_brace == 0:
                depth_bracket = max(0, depth_bracket - 1)
        if (c == "\n" or c == ";") and not in_quote and depth_brace == 0 and depth_bracket == 0:
            cmd = "".join(buf).strip()
            if cmd:
                out.append((start, cmd))
            buf = []
            blank = True
            if c == "\n":
                line += 1
            start = line
            i += 1
            continue
        if c == "\n":
            line += 1
        buf.append(c)
        if not c.isspace():
            blank = False
        i += 1
    cmd = "".join(buf).strip()
    if cmd:
        out.append((start, cmd))
    return out


class _Parser:
    def __init__(self) -> None:
        self.sdc = Sdc()
        self.vars: Dict[str, str] = {}
        self.skipped: Dict[str, int] = {}
        self.pending_groups: List[Tuple[str, List[List[str]]]] = []
        self.generated: List[Tuple[str, Optional[str], List[str]]] = []

    # ---------------------------------------------------------- tokenizing

    def words(self, cmd: str) -> List[object]:
        """Tcl words of one command; [..] is evaluated, {..} kept literal."""
        out: List[object] = []
        i, n = 0, len(cmd)
        while i < n:
            c = cmd[i]
            if c.isspace():
                i += 1
                continue
            if c == "{":
                j = self._match(cmd, i, "{", "}")
                out.append(cmd[i + 1:j])
                i = j + 1
            elif c == "[":
                j = self._match(cmd, i, "[", "]")
                out.append(self.evaluate(cmd[i + 1:j]))
                i = j + 1
            elif c == '"':
                j = cmd.find('"', i + 1)
                if j < 0:
                    j = n
                out.append(self._subst(cmd[i + 1:j]))
                i = j + 1
            else:
                j = i
                while j < n and not cmd[j].isspace():
                    if cmd[j] == "[":
                        j = self._match(cmd, j, "[", "]")
                    j += 1
                word = cmd[i:j]
                if "[" in word and not word.startswith("["):
                    out.append(self._subst(word))       # e.g. data[3]
                else:
                    out.append(self._subst(word))
                i = j
        return out

    @staticmethod
    def _match(s: str, i: int, op: str, cl: str) -> int:
        depth = 0
        for j in range(i, len(s)):
            if s[j] == "\\":
                continue
            if s[j] == op:
                depth += 1
            elif s[j] == cl:
                depth -= 1
                if depth == 0:
                    return j
        return len(s) - 1

    def _subst(self, word: str) -> str:
        if "$" not in word:
            return word
        out = []
        size = 0
        i = 0
        while i < len(word):
            if word[i] == "$":
                j = i + 1
                if j < len(word) and word[j] == "{":
                    k = word.find("}", j)
                    if k < 0:                   # no closing brace: plain text
                        out.append(word[i:])
                        break
                    name = word[j + 1:k]
                    j = k + 1
                else:
                    while j < len(word) and (word[j].isalnum() or word[j] == "_"):
                        j += 1
                    name = word[i + 1:j]
                piece = self.vars.get(name, "")
                i = j
            else:
                piece = word[i]
                i += 1
            size += len(piece)
            if size > MAX_VALUE:
                raise SdcError(f"a substituted value grows past {MAX_VALUE} characters")
            out.append(piece)
        return "".join(out)

    @staticmethod
    def _names(value: object) -> List[str]:
        if isinstance(value, _Obj):
            return list(value.names)
        if isinstance(value, list):
            out: List[str] = []
            for v in value:
                out += _Parser._names(v)
            return out
        return str(value).replace("{", " ").replace("}", " ").split()

    # ---------------------------------------------------------- evaluation

    def evaluate(self, cmd: str) -> object:
        w = self.words(cmd)
        if not w:
            return ""
        name = str(w[0])
        args = w[1:]
        if name in ("get_ports", "get_pins", "get_nets", "get_clocks", "get_cells",
                    "get_registers", "get_keepers"):
            names: List[str] = []
            skip = False
            for a in args:
                if skip:
                    skip = False
                    continue
                if isinstance(a, str) and a.startswith("-"):
                    if a in ("-of_objects", "-filter", "-of", "-hsc"):
                        skip = True
                    continue
                names += self._names(a)
            return _Obj(name[4:], names)
        if name in ("all_clocks",):
            return _Obj("clocks", list(self.sdc.clocks))
        if name in ("all_inputs",):
            return _Obj("ports", ["*"])
        if name == "list":
            return [a for a in args]
        if name == "concat":
            return self._names(list(args))
        if name == "expr":
            return " ".join(str(a) for a in args)
        self.command(name, args, 0)
        return ""

    def command(self, name: str, args: List[object], line: int) -> None:
        handler = getattr(self, "cmd_" + name, None)
        if handler is None:
            self.skipped[name] = self.skipped.get(name, 0) + 1
            return
        handler(args, line)

    @staticmethod
    def _options(args: List[object], with_value: Set[str]) -> Tuple[Dict[str, object], List[object]]:
        opts: Dict[str, object] = {}
        rest: List[object] = []
        multi: Dict[str, List[object]] = {}
        i = 0
        while i < len(args):
            a = args[i]
            if isinstance(a, str) and a.startswith("-") and not _is_number(a):
                if a in with_value and i + 1 < len(args):
                    multi.setdefault(a, []).append(args[i + 1])
                    opts[a] = args[i + 1]
                    i += 2
                    continue
                opts[a] = True
            else:
                rest.append(a)
            i += 1
        opts["__multi__"] = multi
        return opts, rest

    def cmd_set(self, args: List[object], line: int) -> None:
        if len(args) >= 2:
            v = args[1]
            self.vars[str(args[0])] = " ".join(self._names(v)) if not isinstance(v, str) else v

    def cmd_create_clock(self, args: List[object], line: int) -> None:
        opts, rest = self._options(args, {"-name", "-period", "-waveform", "-comment"})
        targets: List[str] = []
        for r in rest:
            targets += self._names(r)
        name = str(opts["-name"]) if "-name" in opts else (targets[0] if targets else "")
        if not name:
            self.sdc.notes.append(f"line {line}: create_clock without a name or target skipped")
            return
        self.sdc.clocks[name] = targets[0] if targets else ""
        if len(targets) > 1:
            self.sdc.notes.append(f"line {line}: clock '{name}' has several targets; "
                                  f"only '{targets[0]}' is used")

    def cmd_create_generated_clock(self, args: List[object], line: int) -> None:
        opts, rest = self._options(args, {
            "-name", "-source", "-divide_by", "-multiply_by", "-edges", "-edge_shift",
            "-duty_cycle", "-master_clock", "-comment", "-phase", "-offset"})
        targets: List[str] = []
        for r in rest:
            targets += self._names(r)
        name = str(opts["-name"]) if "-name" in opts else (targets[0] if targets else "")
        if not name or not targets:
            self.sdc.notes.append(f"line {line}: create_generated_clock without a target skipped")
            return
        self.sdc.clocks[name] = targets[0]

    def cmd_set_clock_groups(self, args: List[object], line: int) -> None:
        opts, _ = self._options(args, {"-group", "-name", "-comment"})
        groups = [self._names(g) for g in opts["__multi__"].get("-group", [])]  # type: ignore
        kind = "async" if "-asynchronous" in opts else "exclusive"
        self.pending_groups.append((kind, groups))

    def cmd_set_false_path(self, args: List[object], line: int) -> None:
        opts, _ = self._options(args, {"-from", "-to", "-through", "-rise_from", "-fall_from",
                                       "-rise_to", "-fall_to", "-comment"})
        f, t = opts.get("-from"), opts.get("-to")
        if isinstance(f, _Obj) and isinstance(t, _Obj) and f.kind == "clocks" and t.kind == "clocks":
            for a in f.names:
                for b in t.names:
                    if a != b:
                        self.sdc.async_pairs.add(frozenset((a, b)))
        else:
            self.skipped["set_false_path"] = self.skipped.get("set_false_path", 0) + 1

    def cmd_set_input_delay(self, args: List[object], line: int) -> None:
        opts, rest = self._options(args, {"-clock", "-reference_pin", "-comment"})
        clk = opts.get("-clock")
        if clk is None:
            return
        cname = self._names(clk)
        if not cname:
            return
        ports: List[str] = []
        for r in rest:
            if isinstance(r, str) and _is_number(r):
                continue
            ports += self._names(r)
        for p in ports:
            if not _is_number(p):
                self.sdc.inputs.setdefault(p, cname[0])

    def cmd_set_case_analysis(self, args: List[object], line: int) -> None:
        if len(args) < 2:
            return
        v = str(args[0]).lower()
        val = {"0": 0, "1": 1, "zero": 0, "one": 1}.get(v)
        if val is None:
            return
        for a in args[1:]:
            for p in self._names(a):
                self.sdc.constants[p.replace("/", ".")] = val

    # ---------------------------------------------------------------- finish

    def finish(self) -> Sdc:
        sdc = self.sdc
        all_clocks = set(sdc.clocks)

        def expand(names: List[str]) -> Set[str]:
            import fnmatch
            out: Set[str] = set()
            for n in names:
                hits = {c for c in all_clocks if fnmatch.fnmatchcase(c, n)}
                out |= hits or {n}
            return out

        for kind, groups in self.pending_groups:
            sets = [expand(g) for g in groups if g]
            target = sdc.async_pairs if kind == "async" else sdc.exclusive_pairs
            if len(sets) == 1:
                sets.append(all_clocks - sets[0])
            for i in range(len(sets)):
                for j in range(i + 1, len(sets)):
                    for a in sets[i]:
                        for b in sets[j]:
                            if a != b:
                                target.add(frozenset((a, b)))
        sdc.clocks = {k: v.replace("/", ".") for k, v in sdc.clocks.items()}
        if self.skipped:
            n = sum(self.skipped.values())
            kinds = ", ".join(sorted(self.skipped)[:8])
            sdc.notes.append(f"SDC: {n} command(s) not relevant to crossings were skipped ({kinds})")
        return sdc


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def parse_sdc(text: str) -> Sdc:
    p = _Parser()
    for line, cmd in _split_commands(text):
        w = p.words(cmd)
        if not w or not isinstance(w[0], str):
            continue
        p.command(w[0], w[1:], line)
    return p.finish()


def load_sdc(path: str) -> Sdc:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return parse_sdc(fh.read())
    except OSError as e:
        raise SdcError(f"cannot read {path}: {e}")
