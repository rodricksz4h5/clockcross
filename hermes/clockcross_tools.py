"""clockcross tools for Hermes: clock- and reset-domain crossing checks on local RTL.

The analysis is clockcross's own (``clockcross.api.check``); this module checks
what the agent asked for, admits every file the design will read through Hermes'
read rules before Yosys runs, and shapes the result into bounded, paged JSON.
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
import time
from collections import Counter, OrderedDict
from typing import Any, Dict, Iterable, List, Optional, Tuple

MAX_FILES = 5000
MAX_DIRS = 200
MAX_PAGE = 500
DEFAULT_PAGE = 50
MAX_LISTED = 100                # clock domains and notes returned inline
CACHE_RESULTS = 4
YOSYS_SECONDS = 600             # every Yosys run of one tool call together
MAX_READ_BYTES = 64 * 1024 * 1024  # one file the design reads
GLOB_ENTRIES = 200_000          # directory entries one glob may visit
GLOB_SECONDS = 20
SEVERITIES = ("error", "warning", "info")
FRONTENDS = ("auto", "slang", "verilog")
STATUSES = ("synchronized", "gray", "qualified", "violation")


# --- Paths (same guards as Hermes' read_file) -------------------------------------
def _read_block_error(abs_path: str) -> Any:
    """Honour Hermes' read denylist when running inside the agent.

    Outside a Hermes runtime the module is absent and there is no denylist to
    apply. If the check itself fails, the read is refused: a denylist that
    could not be consulted is not a pass.
    """
    try:
        from agent.file_safety import get_read_block_error
    except Exception:
        return None
    try:
        return get_read_block_error(abs_path)
    except Exception as exc:
        return f"Refusing to read {abs_path}: the read denylist check failed ({type(exc).__name__})"


_REFUSED_ROOTS = ("/proc", "/dev", "/sys")


def _under_refused_root(path: str) -> bool:
    candidates = [os.path.abspath(path)]
    try:
        candidates.append(os.path.realpath(path))
    except (OSError, ValueError):
        pass
    return any(c == r or c.startswith(r + "/") for c in candidates for r in _REFUSED_ROOTS)


def _admit(raw: Any, name: str, want_dir: bool = False) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"'{name}' must be a non-empty string")
    path = os.path.expanduser(raw.strip())
    blocked = _read_block_error(path) or _read_block_error(os.path.abspath(path))
    if blocked:
        raise ValueError(blocked)
    if _under_refused_root(path) or (
            os.name == "nt" and re.match(r"^[\\/]{2}[.?][\\/]|^\\\?\?\\", path)):
        raise ValueError(f"Refusing to read {path}: device and namespace paths are not design files")
    try:
        st = os.stat(path)
    except FileNotFoundError:
        raise ValueError(f"Path not found: {path}") from None
    except OSError as exc:
        raise ValueError(f"Cannot access {path}: {exc.strerror or exc}") from None
    if want_dir:
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"{name}: {path} is not a directory")
    elif not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{name}: {path} is not a regular file")
    return os.path.abspath(path)


# --- Bounded wildcard expansion ----------------------------------------------------
def _glob_regex(pattern: str) -> "re.Pattern[str]":
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = pattern.find("]", i + 1)
            if j < 0:
                out.append(re.escape(c))
                i += 1
            else:
                body = pattern[i + 1:j]
                out.append("[" + ("^" + body[1:] if body.startswith("!") else body) + "]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z", re.I if os.name == "nt" else 0)


def _expand(patterns: Iterable[str]) -> List[str]:
    """Like clockcross's own wildcard expansion, with a cap on files, entries and time."""
    out: List[str] = []
    deadline = time.monotonic() + GLOB_SECONDS
    visited = 0
    for raw in patterns:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("'files' entries must be non-empty strings")
        pattern = os.path.expanduser(raw.strip())
        if not any(ch in pattern for ch in "*?[") or os.path.exists(pattern):
            out.append(pattern)
            continue
        norm = os.path.abspath(pattern).replace("\\", "/")
        parts = norm.split("/")
        fixed = next(i for i, p in enumerate(parts) if any(ch in p for ch in "*?["))
        root = "/".join(parts[:fixed]) or "/"
        if os.name == "nt" and root.endswith(":"):
            root += "/"
        regex = _glob_regex(norm)
        blocked = _read_block_error(root) or _read_block_error(os.path.abspath(root))
        if blocked:
            raise ValueError(blocked)
        hits = []
        for dirpath, dirnames, filenames in os.walk(root):
            visited += len(dirnames) + len(filenames)
            if visited > GLOB_ENTRIES or time.monotonic() > deadline:
                raise ValueError(f"'{raw}' covers too much of the file system; name a narrower directory")
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            base = dirpath.replace("\\", "/").rstrip("/")
            for name in filenames:
                if not name.startswith(".") and regex.match(f"{base}/{name}"):
                    hits.append(os.path.normpath(os.path.join(dirpath, name)))
                    if len(out) + len(hits) > MAX_FILES:
                        raise ValueError(f"more than {MAX_FILES} input files")
        if not hits:
            raise ValueError(f"no files match {raw}")
        out += sorted(hits)
    return out


# --- Argument checks -----------------------------------------------------------------
def _str_list(args: dict, key: str, cap: int) -> List[str]:
    v = args.get(key)
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ValueError(f"'{key}' must be a list of strings")
    if len(v) > cap:
        raise ValueError(f"'{key}' lists {len(v)} entries; at most {cap} are accepted")
    return v


def _str_map(args: dict, key: str) -> Dict[str, str]:
    v = args.get(key)
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise ValueError(f"'{key}' must be an object of name: value")
    out = {}
    for k, val in v.items():
        if isinstance(val, bool) or not isinstance(val, (str, int)):
            raise ValueError(f"'{key}.{k}' must be a string or an integer")
        out[str(k)] = str(val)
    return out


def _int_arg(args: dict, key: str, default: int, cap: int, minimum: int) -> int:
    v = args.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or v < minimum:
        raise ValueError(f"'{key}' must be an integer of at least {minimum}")
    return min(v, cap)


def _bool_arg(args: dict, key: str) -> bool:
    v = args.get(key, False)
    if not isinstance(v, bool):
        raise ValueError(f"'{key}' must be true or false")
    return v


def _choice(args: dict, key: str, allowed: Iterable[str], default: Optional[str]) -> Optional[str]:
    v = args.get(key, default)
    if v is not None and v not in allowed:
        raise ValueError(f"'{key}' must be one of {', '.join(allowed)}")
    return v


# --- Yosys messages ------------------------------------------------------------------
_MODULE_MISSING = re.compile(
    r"ERROR: Module `\\?[\w$]+' referenced in module `\\?[\w$]+' in cell `[\w$\\.\[\]]+' "
    r"is not part of the design\.\Z")
# The include name comes from an admitted source file.
_INCLUDE_MISSING = re.compile(r"ERROR: Can't open include file `[^`'\n]{1,512}'!\Z")


def _redact(log: str, reads: List[str]) -> str:
    """Keep Yosys lines about the admitted design files, and nothing that could
    quote another file: a message located elsewhere may carry its contents."""
    if not log:
        return ""
    prefixes = {os.path.normcase(p.replace("\\", "/")) + ":" for p in reads}
    keep = []
    for line in log.splitlines():
        s = line.strip()
        head = os.path.normcase(s.replace("\\", "/"))
        if (any(head.startswith(p) for p in prefixes) or s.startswith("hint:")
                or _MODULE_MISSING.match(s) or _INCLUDE_MISSING.match(s)):
            keep.append(s)
    return "\n".join(keep[-25:])


# --- Running clockcross ------------------------------------------------------------
_cache: "OrderedDict[str, Any]" = OrderedDict()
_lock = threading.Lock()


def _fingerprint(paths: List[str]) -> List[Tuple[str, int, int]]:
    out = []
    for p in paths:
        st = os.stat(p)
        out.append((p, st.st_size, st.st_mtime_ns))
    return out


def _yowasp_version() -> str:
    try:
        from importlib.metadata import version
        return version("yowasp-yosys")
    except Exception:
        return "unknown"


class _YosysRefused(ValueError):
    def __init__(self, message: str, log: str):
        super().__init__(message)
        self.log = log


def _run(args: dict):
    """Admit every input and every file the design reads, then run clockcross once
    per distinct request; return (result, fail_on)."""
    from clockcross import __version__
    from clockcross.api import check
    from clockcross.config import Config, load_config
    from clockcross.frontend import FrontendError, design_reads

    cfg = Config()
    config_path = None
    if args.get("config") is not None:
        config_path = _admit(args.get("config"), "config")
        cfg = load_config(config_path)
    expanded = _expand(_str_list(args, "files", MAX_FILES) or cfg.files)
    if not expanded:
        raise ValueError("Give 'files' (Verilog/SystemVerilog sources, or one Yosys JSON netlist) "
                         "or a 'config' project file that lists them.")
    files = [_admit(f, "files") for f in expanded]
    include_dirs = [_admit(d, "include_dirs", want_dir=True)
                    for d in _str_list(args, "include_dirs", MAX_DIRS)]
    cfg.include_dirs = [_admit(d, "config include_dirs", want_dir=True) for d in cfg.include_dirs]
    sdc = [_admit(s, "sdc") for s in _str_list(args, "sdc", 20)]
    if cfg.sdc:
        cfg.sdc = _admit(cfg.sdc, "config sdc")
    top = args.get("top")
    if top is not None and not isinstance(top, str):
        raise ValueError("'top' must be a string")
    frontend = _choice(args, "frontend", FRONTENDS, None)
    defines = _str_map(args, "defines")
    parameters = _str_map(args, "parameters")

    netlist = len(files) == 1 and files[0].lower().endswith(".json")
    if netlist:
        reads = files
    else:
        # Each file is admitted before it is opened; the sandbox Yosys runs in
        # holds copies of exactly these files and nothing else.
        reads = design_reads(files, cfg.include_dirs + include_dirs,
                             admit=lambda p: _admit(p, "file read by the design"),
                             max_bytes=MAX_READ_BYTES)
    key = json.dumps({
        "clockcross": __version__, "yosys": _yowasp_version(),
        "config": config_path and _fingerprint([config_path]),
        "reads": _fingerprint(reads), "files": files, "inc": cfg.include_dirs + include_dirs,
        "sdc": _fingerprint(sdc + ([cfg.sdc] if cfg.sdc else [])),
        "top": top, "frontend": frontend, "defines": defines, "parameters": parameters,
    }, sort_keys=True)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    try:
        res = check(cfg, files=files, top=top, include_dirs=include_dirs, defines=defines,
                    parameters=parameters, sdc=sdc, frontend=frontend,
                    resolve_links=False, isolated=True, timeout=YOSYS_SECONDS,
                    reads=None if netlist else reads)
    except FrontendError as exc:
        raise _YosysRefused(str(exc), _redact(exc.log, reads)) from None
    entry = (res, cfg.fail_on)
    with _lock:
        _cache[key] = entry
        while len(_cache) > CACHE_RESULTS:
            _cache.popitem(last=False)
    return entry


def _err(message: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": message, **extra})


def _guarded(fn):
    def handler(args: dict, **kwargs) -> str:
        try:
            return json.dumps(fn(args if isinstance(args, dict) else {}))
        except _YosysRefused as exc:
            return _err(str(exc), yosys_log=exc.log or (
                "Yosys's messages name no admitted design file and are not shown; run clockcross "
                "locally with --keep DIR to read them."))
        except Exception as exc:  # the tool contract is a JSON string, never a raise
            return _err(str(exc))
    handler.__name__ = fn.__name__
    return handler


def _page(items: List[dict], args: dict) -> dict:
    offset = _int_arg(args, "offset", 0, 10 ** 9, 0)
    limit = _int_arg(args, "limit", DEFAULT_PAGE, MAX_PAGE, 1)
    page = items[offset:offset + limit]
    end = offset + len(page)
    return {"total": len(items), "offset": offset, "returned": len(page),
            "next_offset": end if end < len(items) else None, "items": page}


@_guarded
def cdc_check(args: dict) -> dict:
    from clockcross.analysis import RULES
    from clockcross.report import counts, failed, hints

    min_sev = _choice(args, "min_severity", SEVERITIES, "info")
    rules = set(_str_list(args, "rules", 50))
    unknown = sorted(rules - set(RULES))
    if unknown:
        raise ValueError(f"unknown rule(s) {', '.join(unknown)}; rules are {', '.join(RULES)}")
    include_waived = _bool_arg(args, "include_waived")
    _int_arg(args, "offset", 0, 10 ** 9, 0)
    _int_arg(args, "limit", DEFAULT_PAGE, MAX_PAGE, 1)
    res, fail_on = _run(args)
    keep = SEVERITIES[:SEVERITIES.index(min_sev) + 1]
    chosen = [f for f in res.findings
              if f.severity in keep and (not rules or f.rule in rules)
              and (include_waived or not f.waived)]
    page = _page([f.to_dict() for f in chosen], args)
    seen = sorted({i["rule"] for i in page["items"]})
    domains = dict(list(res.domains.items())[:MAX_LISTED])
    return {
        "ok": True, "top": res.top, "passed": not failed(res.findings, fail_on), "fail_on": fail_on,
        "summary": counts(res.findings),
        "by_rule": dict(Counter(f.rule for f in res.findings if not f.waived)),
        "stats": res.stats,
        "clock_domains": domains,
        "clock_domains_total": len(res.domains),
        "reset_domains": len(res.reset_domains),
        "crossings": {"clock": dict(Counter(c.status for c in res.crossings)),
                      "reset": dict(Counter(c.status for c in res.reset_crossings))},
        "hints": hints(res.findings),
        "notes": res.notes[:MAX_LISTED],
        "findings": page,
        "rules": {r: RULES[r][1] for r in seen if r in RULES},
    }


@_guarded
def cdc_crossings(args: dict) -> dict:
    kind = _choice(args, "kind", ("clock", "reset", "all"), "all")
    status = _choice(args, "status", STATUSES, None)
    _int_arg(args, "offset", 0, 10 ** 9, 0)
    _int_arg(args, "limit", DEFAULT_PAGE, MAX_PAGE, 1)
    res, _ = _run(args)
    rows = []
    if kind in ("clock", "all"):
        rows += [{"kind": "clock", **c.to_dict()} for c in res.crossings]
    if kind in ("reset", "all"):
        rows += [{"kind": "reset", **c.to_dict()} for c in res.reset_crossings]
    if status is not None:
        rows = [r for r in rows if r["status"] == status]
    return {"ok": True, "top": res.top, "crossings": _page(rows, args)}


# --- Schemas -------------------------------------------------------------------------
_DESIGN = {
    "files": {"type": "array", "items": {"type": "string"},
              "description": "Verilog/SystemVerilog source files (globs allowed, e.g. rtl/**/*.sv), "
                             "or one Yosys JSON netlist (.json). Optional when 'config' lists them."},
    "top": {"type": "string", "description": "Top module name. Required for sources unless the config sets it."},
    "config": {"type": "string", "description": "Path to a clockcross.toml project file: files, top, "
               "clocks, synchronous clock groups, input/reset clocks, reset order, constants, SDC and "
               "waivers with reasons. Paths in it are relative to the file."},
    "include_dirs": {"type": "array", "items": {"type": "string"}, "description": "`include search directories."},
    "defines": {"type": "object", "description": "Preprocessor defines, NAME: VALUE (VALUE may be empty)."},
    "parameters": {"type": "object", "description": "Top-level parameter overrides, NAME: VALUE."},
    "sdc": {"type": "array", "items": {"type": "string"},
            "description": "SDC files: create_clock, set_clock_groups, set_input_delay, set_case_analysis."},
    "frontend": {"type": "string", "enum": list(FRONTENDS),
                 "description": "Yosys reader: slang (full SystemVerilog) or verilog. Default auto."},
}
_PAGING = {
    "offset": {"type": "integer", "description": "First row to return (0-based). Default 0."},
    "limit": {"type": "integer", "description": f"Rows to return. Default {DEFAULT_PAGE}, capped at {MAX_PAGE}."},
}

CDC_CHECK = {
    "name": "cdc_check",
    "description": (
        "Check a local Verilog/SystemVerilog design for unsafe clock-domain and reset-domain crossings "
        "(what SpyGlass CDC or Questa CDC check): signals crossing clocks without a synchronizer, logic or "
        "convergence before a synchronizer, multi-bit buses synchronized bit by bit without Gray coding, "
        "reconvergence, asynchronous resets from another domain, paths between reset domains, gated and "
        "muxed clocks. Returns pass/fail, counts by severity and rule, the clock domains found, crossing "
        "counts, fix hints and the findings (paged) with source locations. Static analysis only: the "
        "design is read by Yosys and never simulated."
    ),
    "parameters": {"type": "object", "properties": {
        **_DESIGN,
        "min_severity": {"type": "string", "enum": list(SEVERITIES),
                         "description": "Lowest severity to list. Default info (all)."},
        "rules": {"type": "array", "items": {"type": "string"},
                  "description": "Only these rules, e.g. [\"CDC-UNSYNC\", \"RDC-CROSS\"]."},
        "include_waived": {"type": "boolean", "description": "List findings waived by the config too. Default false."},
        **_PAGING,
    }},
}

CDC_CROSSINGS = {
    "name": "cdc_crossings",
    "description": (
        "List every clock-domain and reset-domain crossing of a local Verilog/SystemVerilog design, safe ones "
        "included, with source and destination signals, domains, width and how each is handled "
        "(synchronized, gray, qualified or violation). Use it to review the synchronizers a design relies on; "
        "cdc_check reports only the problems. Same design arguments as cdc_check; results are reused."
    ),
    "parameters": {"type": "object", "properties": {
        **_DESIGN,
        "kind": {"type": "string", "enum": ["clock", "reset", "all"], "description": "Default all."},
        "status": {"type": "string", "enum": list(STATUSES),
                   "description": "Only crossings with this handling."},
        **_PAGING,
    }},
}
