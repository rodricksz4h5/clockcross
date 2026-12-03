"""clockcross tools for Hermes: clock- and reset-domain crossing checks on local RTL.

The analysis is clockcross's own (``clockcross.api.check``); this module checks
what the agent asked for, keeps the reads inside Hermes' read rules, and shapes
the result into bounded, paged JSON.
"""

from __future__ import annotations

import json
import os
import re
import stat
import threading
from collections import Counter, OrderedDict
from typing import Any, Dict, List, Optional, Tuple

MAX_FILES = 5000
MAX_DIRS = 200
MAX_PAGE = 500
DEFAULT_PAGE = 50
CACHE_RESULTS = 4
SEVERITIES = ("error", "warning", "info")
FRONTENDS = ("auto", "slang", "verilog")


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


_REFUSED_ROOTS = ("/proc", "/dev")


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


# --- Running clockcross ------------------------------------------------------------
_cache: "OrderedDict[str, Any]" = OrderedDict()
_lock = threading.Lock()


def _fingerprint(paths: List[str]) -> List[Tuple[str, int, int]]:
    out = []
    for p in paths:
        st = os.stat(p)
        out.append((p, st.st_size, st.st_mtime_ns))
    return out


def _run(args: dict):
    """Admit every input, run clockcross once per distinct request, return (result, fail_on)."""
    from clockcross.api import check, expand_files
    from clockcross.config import Config, load_config

    cfg = Config()
    config_path = None
    if args.get("config") is not None:
        config_path = _admit(args.get("config"), "config")
        cfg = load_config(config_path)
    raw_files = _str_list(args, "files", MAX_FILES)
    expanded = expand_files(raw_files or cfg.files)
    if not expanded:
        raise ValueError("Give 'files' (Verilog/SystemVerilog sources, or one Yosys JSON netlist) "
                         "or a 'config' project file that lists them.")
    if len(expanded) > MAX_FILES:
        raise ValueError(f"{len(expanded)} input files; at most {MAX_FILES} are accepted")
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
    frontend = args.get("frontend")
    if frontend is not None and frontend not in FRONTENDS:
        raise ValueError(f"'frontend' must be one of {', '.join(FRONTENDS)}")
    defines = _str_map(args, "defines")
    parameters = _str_map(args, "parameters")

    key = json.dumps({
        "config": config_path and _fingerprint([config_path]),
        "files": _fingerprint(files), "inc": include_dirs, "sdc": _fingerprint(sdc + ([cfg.sdc] if cfg.sdc else [])),
        "top": top, "frontend": frontend, "defines": defines, "parameters": parameters,
    }, sort_keys=True)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    res = check(cfg, files=files, top=top, include_dirs=include_dirs, defines=defines,
                parameters=parameters, sdc=sdc, frontend=frontend)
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
        except Exception as exc:  # the tool contract is a JSON string, never a raise
            log = getattr(exc, "log", "")
            return _err(str(exc), **({"yosys_log": log[-4000:]} if log else {}))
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

    res, fail_on = _run(args)
    min_sev = args.get("min_severity", "info")
    if min_sev not in SEVERITIES:
        raise ValueError(f"'min_severity' must be one of {', '.join(SEVERITIES)}")
    keep = SEVERITIES[:SEVERITIES.index(min_sev) + 1]
    rules = set(_str_list(args, "rules", 50))
    include_waived = bool(args.get("include_waived", False))
    chosen = [f for f in res.findings
              if f.severity in keep and (not rules or f.rule in rules)
              and (include_waived or not f.waived)]
    page = _page([f.to_dict() for f in chosen], args)
    seen = sorted({i["rule"] for i in page["items"]})
    return {
        "ok": True, "top": res.top, "passed": not failed(res.findings, fail_on), "fail_on": fail_on,
        "summary": counts(res.findings),
        "by_rule": dict(Counter(f.rule for f in res.findings if not f.waived)),
        "stats": res.stats,
        "clock_domains": res.domains,
        "reset_domains": len(res.reset_domains),
        "crossings": {"clock": dict(Counter(c.status for c in res.crossings)),
                      "reset": dict(Counter(c.status for c in res.reset_crossings))},
        "hints": hints(res.findings),
        "notes": res.notes,
        "findings": page,
        "rules": {r: RULES[r][1] for r in seen if r in RULES},
    }


@_guarded
def cdc_crossings(args: dict) -> dict:
    res, _ = _run(args)
    kind = args.get("kind", "all")
    if kind not in ("clock", "reset", "all"):
        raise ValueError("'kind' must be clock, reset or all")
    status = args.get("status")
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
        "status": {"type": "string", "enum": ["synchronized", "gray", "qualified", "violation"],
                   "description": "Only crossings with this handling."},
        **_PAGING,
    }},
}
