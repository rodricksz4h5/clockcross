"""Project file (clockcross.toml) and waivers."""
from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .analysis import Finding, Options

try:
    import tomllib as _toml
except ImportError:                      # Python < 3.11
    import tomli as _toml  # type: ignore


class ConfigError(Exception):
    pass


@dataclass
class Waiver:
    rule: str = "*"
    src: str = "*"
    dst: str = "*"
    reason: str = ""
    used: int = 0

    def matches(self, f: Finding) -> bool:
        if not fnmatch.fnmatchcase(f.rule, self.rule):
            return False
        return _any_match(f.src, self.src) and _any_match(f.dst, self.dst)


def _any_match(value: str, pattern: str) -> bool:
    if pattern == "*" or fnmatch.fnmatchcase(value, pattern):
        return True
    for part in value.split(", "):
        if fnmatch.fnmatchcase(part, pattern) or fnmatch.fnmatchcase(part.split("[")[0], pattern):
            return True
    return False


@dataclass
class Config:
    top: Optional[str] = None
    files: List[str] = field(default_factory=list)
    include_dirs: List[str] = field(default_factory=list)
    defines: Dict[str, str] = field(default_factory=dict)
    parameters: Dict[str, str] = field(default_factory=dict)
    frontend: str = "auto"
    sdc: Optional[str] = None
    fail_on: str = "error"
    options: Options = field(default_factory=Options)
    waivers: List[Waiver] = field(default_factory=list)


_TOP_KEYS = {"sdc", "top", "files", "include_dirs", "defines", "parameters", "frontend", "fail_on",
             "options", "clocks", "synchronous", "inputs", "resets", "reset_order", "reset_groups", "quiet_resets", "constants", "static",
             "waive"}
_OPTION_KEYS = {"min_sync_stages", "reconvergence_depth", "qualifier_depth"}


def load_config(path: str) -> Config:
    try:
        with open(path, "rb") as fh:
            data = _toml.load(fh)
    except OSError as e:
        raise ConfigError(f"cannot read {path}: {e}")
    except _toml.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}")
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise ConfigError(f"{path}: unknown key(s): {', '.join(sorted(unknown))}")
    base = os.path.dirname(os.path.abspath(path))

    def rel(p: str) -> str:
        return p if os.path.isabs(p) else os.path.normpath(os.path.join(base, p))

    cfg = Config()
    cfg.top = data.get("top")
    cfg.files = [rel(f) for f in data.get("files", [])]
    cfg.include_dirs = [rel(f) for f in data.get("include_dirs", [])]
    cfg.defines = {str(k): str(v) for k, v in data.get("defines", {}).items()}
    cfg.parameters = {str(k): str(v) for k, v in data.get("parameters", {}).items()}
    cfg.frontend = data.get("frontend", "auto")
    cfg.sdc = rel(data["sdc"]) if data.get("sdc") else None
    cfg.fail_on = data.get("fail_on", "error")
    if cfg.fail_on not in ("error", "warning", "info", "never"):
        raise ConfigError(f"{path}: fail_on must be error, warning, info or never")

    o = cfg.options
    opt = data.get("options", {})
    bad = set(opt) - _OPTION_KEYS
    if bad:
        raise ConfigError(f"{path}: unknown option(s): {', '.join(sorted(bad))}")
    o.min_stages = int(opt.get("min_sync_stages", o.min_stages))
    o.reconv_depth = int(opt.get("reconvergence_depth", o.reconv_depth))
    o.qualifier_depth = int(opt.get("qualifier_depth", o.qualifier_depth))
    if o.min_stages < 1:
        raise ConfigError(f"{path}: min_sync_stages must be at least 1")
    o.clocks = {str(k): str(v) for k, v in data.get("clocks", {}).items()}
    o.synchronous = [list(map(str, g)) for g in data.get("synchronous", [])]
    o.inputs = {str(k): str(v) for k, v in data.get("inputs", {}).items()}
    o.resets = {str(k): str(v) for k, v in data.get("resets", {}).items()}
    o.constants = {str(k): int(v) for k, v in data.get("constants", {}).items()}
    o.static = [str(s) for s in data.get("static", [])]
    o.quiet_resets = [str(s) for s in data.get("quiet_resets", [])]
    for key in ("reset_order", "reset_groups"):
        groups = data.get(key, [])
        if not isinstance(groups, list) or any(not isinstance(g, list) or len(g) < 2
                                               for g in groups):
            raise ConfigError(f"{path}: {key} must be a list of lists of two or more resets")
        setattr(o, key, [list(map(str, g)) for g in groups])

    for w in data.get("waive", []):
        extra = set(w) - {"rule", "from", "to", "reason"}
        if extra:
            raise ConfigError(f"{path}: unknown waiver key(s): {', '.join(sorted(extra))}")
        if not str(w.get("reason", "")).strip():
            raise ConfigError(f"{path}: every [[waive]] entry needs a reason")
        cfg.waivers.append(Waiver(str(w.get("rule", "*")), str(w.get("from", "*")),
                                  str(w.get("to", "*")), str(w["reason"])))
    return cfg


def apply_waivers(findings: List[Finding], waivers: List[Waiver]) -> List[str]:
    """Mark waived findings; return notes about waivers that matched nothing."""
    for f in findings:
        for w in waivers:
            if w.matches(f):
                f.waived = True
                f.waive_reason = w.reason
                w.used += 1
                break
    return [f"waiver matched nothing: rule={w.rule} from={w.src} to={w.dst} ({w.reason})"
            for w in waivers if not w.used]
