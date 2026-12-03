"""Library entry points shared by the command line and integrations."""
from __future__ import annotations

import glob
import os
import tempfile
from typing import Dict, List, Optional, Sequence, Tuple

from .analysis import Options, Result, analyze
from .config import Config, ConfigError, apply_waivers
from .frontend import Sources, design_reads, synthesize  # noqa: F401  (design_reads re-exported)
from .netlist import Netlist, load
from .sdc import load_sdc


def expand_files(files: Sequence[str]) -> List[str]:
    """Expand wildcards ourselves: cmd.exe and PowerShell pass them through,
    and project files have no shell at all."""
    out: List[str] = []
    for f in files:
        if any(ch in f for ch in "*?[") and not os.path.exists(f):
            hits = sorted(glob.glob(f, recursive=True))
            if not hits:
                raise ConfigError(f"no files match {f}")
            out += hits
        else:
            out.append(f)
    return out


def apply_sdc(options: Options, paths: Sequence[str]) -> List[str]:
    """Merge SDC files into the options; return the notes they produced."""
    notes: List[str] = []
    for path in paths:
        sdc = load_sdc(path)
        options.clocks.update(sdc.clocks)
        options.sdc_clocks |= set(sdc.clocks)
        options.async_pairs |= sdc.async_pairs
        options.exclusive_pairs |= sdc.exclusive_pairs
        options.inputs.update(sdc.inputs)
        options.constants.update(sdc.constants)
        notes += sdc.notes
    return notes


def read_design(files: Sequence[str], top: Optional[str], *,
                include_dirs: Sequence[str] = (),
                defines: Optional[Dict[str, str]] = None,
                parameters: Optional[Dict[str, str]] = None,
                frontend: str = "auto",
                keep_dir: Optional[str] = None,
                resolve_links: bool = True,
                isolated: bool = False,
                timeout: Optional[int] = None,
                reads: Optional[Sequence[str]] = None) -> Tuple[Netlist, List[str]]:
    """Read sources (through Yosys) or one Yosys JSON netlist.

    Without keep_dir the Yosys work directory is removed before returning.
    """
    if len(files) == 1 and files[0].lower().endswith(".json"):
        return load(files[0], top), []
    if not top:
        raise ConfigError("a top module is required to read source files")
    src = Sources(files=list(files), top=top, include_dirs=list(include_dirs),
                  defines=dict(defines or {}), parameters=dict(parameters or {}),
                  frontend=frontend or "auto", resolve_links=resolve_links, isolated=isolated,
                  reads=None if reads is None else list(reads))
    if timeout:
        src.timeout = timeout
    if keep_dir:
        path, notes = synthesize(src, keep_dir=keep_dir)
        return load(path, top), notes
    with tempfile.TemporaryDirectory(prefix="clockcross_") as work:
        path, notes = synthesize(src, keep_dir=work)
        return load(path, top), notes


def check(cfg: Optional[Config] = None, *, files: Sequence[str] = (),
          top: Optional[str] = None, include_dirs: Sequence[str] = (),
          defines: Optional[Dict[str, str]] = None,
          parameters: Optional[Dict[str, str]] = None, sdc: Sequence[str] = (),
          frontend: Optional[str] = None, keep_dir: Optional[str] = None,
          resolve_links: bool = True, isolated: bool = False,
          timeout: Optional[int] = None, reads: Optional[Sequence[str]] = None) -> Result:
    """Check one design: a project file's settings, extended by the arguments."""
    cfg = cfg or Config()
    o = cfg.options
    sdc_notes = apply_sdc(o, ([cfg.sdc] if cfg.sdc else []) + list(sdc))
    paths = expand_files(list(files) or cfg.files)
    if not paths:
        raise ConfigError("no input files")
    netlist, front_notes = read_design(
        paths, top or cfg.top, include_dirs=cfg.include_dirs + list(include_dirs),
        defines={**cfg.defines, **(defines or {})},
        parameters={**cfg.parameters, **(parameters or {})},
        frontend=frontend or cfg.frontend, keep_dir=keep_dir,
        resolve_links=resolve_links, isolated=isolated, timeout=timeout, reads=reads)
    res = analyze(netlist, o)
    res.notes += front_notes + sdc_notes
    res.notes += apply_waivers(res.findings, cfg.waivers)
    return res
