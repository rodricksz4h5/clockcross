"""Turn Verilog / SystemVerilog sources into a flattened Yosys JSON netlist."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


class FrontendError(Exception):
    def __init__(self, message: str, log: str = ""):
        super().__init__(message)
        self.log = log


@dataclass
class Sources:
    files: List[str]
    top: str
    include_dirs: List[str] = field(default_factory=list)
    defines: Dict[str, str] = field(default_factory=dict)
    parameters: Dict[str, str] = field(default_factory=dict)
    frontend: str = "auto"          # auto | slang | verilog
    allow_blackboxes: bool = True
    timeout: int = 1800


def yosys_command() -> List[str]:
    """Native Yosys if present, otherwise the WebAssembly build from PyPI."""
    env = os.environ.get("CLOCKCROSS_YOSYS")
    if env:
        return [env]
    exe = shutil.which("yosys")
    if exe:
        return [exe]
    try:
        import yowasp_yosys  # noqa: F401
    except ImportError:
        raise FrontendError(
            "Yosys not found. Install it (https://github.com/YosysHQ/yosys) or run "
            "'pip install yowasp-yosys' for a build that needs no setup.")
    return [sys.executable, "-c", "import yowasp_yosys; yowasp_yosys._run_yosys_argv()"]


def _fwd(path: str) -> str:
    return os.path.abspath(path).replace("\\", "/")


def _q(path: str) -> str:
    return '"' + _fwd(path) + '"'


def _tail_script(top: str) -> List[str]:
    # Keep word-level cells: no technology mapping, and no opt_merge, which
    # would fuse duplicate synchronizers and hide them from the fan-out check.
    return [
        f"hierarchy -top {top}",
        "proc",
        "flatten",
        "opt_expr -mux_undef",
        "opt_clean",
        "write_json out.json",
    ]


def _slang_script(src: Sources, workdir: str, plugin: bool) -> List[str]:
    lines = []
    for d in src.include_dirs:
        lines.append(f"-I {_q(d)}")
    for k, v in src.defines.items():
        lines.append(f"-D {k}={v}" if v not in ("", None) else f"-D {k}")
    for k, v in src.parameters.items():
        lines.append(f"-G {k}={v}")
    for f in src.files:
        lines.append(_q(f))
    with open(os.path.join(workdir, "files.f"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    cmd = f"read_slang --threads 1 --top {src.top}"
    if src.allow_blackboxes:
        cmd += " --empty-blackboxes"
    cmd += " -f files.f"
    script = (["plugin -i slang"] if plugin else []) + [cmd] + _tail_script(src.top)
    return script


def _verilog_script(src: Sources) -> List[str]:
    opts = "-sv"
    for k, v in src.defines.items():
        opts += f" -D{k}={v}" if v not in ("", None) else f" -D{k}"
    for d in src.include_dirs:
        opts += f" -I{_q(d)}"
    script = [f"read_verilog {opts} {_q(f)}" for f in src.files]
    for k, v in src.parameters.items():
        script.append(f"chparam -set {k} {v} {src.top}")
    return script + _tail_script(src.top)


def _run(script: List[str], workdir: str, timeout: int) -> subprocess.CompletedProcess:
    with open(os.path.join(workdir, "run.ys"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(script) + "\n")
    out = os.path.join(workdir, "out.json")
    if os.path.exists(out):
        os.remove(out)
    try:
        return subprocess.run(yosys_command() + ["-q", "-s", "run.ys"], cwd=workdir,
                              capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        raise FrontendError(f"Yosys did not finish within {timeout} s")


def _errors(proc: subprocess.CompletedProcess) -> str:
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    keep = [l for l in text.splitlines()
            if l.strip() and "Preparing to run" not in l]
    marked = [l for l in keep if "error" in l.lower()]
    return "\n".join((marked or keep)[-25:])


def synthesize(src: Sources, keep_dir: Optional[str] = None) -> Tuple[str, List[str]]:
    """Run Yosys; return the path of the JSON netlist and notes for the report."""
    for f in src.files:
        if not os.path.isfile(f):
            raise FrontendError(f"source file not found: {f}")
    workdir = keep_dir or tempfile.mkdtemp(prefix="clockcross_")
    os.makedirs(workdir, exist_ok=True)
    out = os.path.join(workdir, "out.json")

    attempts = []
    if src.frontend in ("auto", "slang"):
        attempts.append(("slang", lambda: _slang_script(src, workdir, plugin=False)))
        attempts.append(("slang", lambda: _slang_script(src, workdir, plugin=True)))
    if src.frontend in ("auto", "verilog"):
        attempts.append(("verilog", lambda: _verilog_script(src)))
    if not attempts:
        raise FrontendError(f"unknown frontend '{src.frontend}'")

    errors: List[Tuple[str, str]] = []
    slang_failed = False
    for name, make in attempts:
        if name == "slang" and slang_failed:
            continue
        proc = _run(make(), workdir, src.timeout)
        if proc.returncode == 0 and os.path.isfile(out):
            notes = []
            if name == "verilog" and slang_failed:
                notes.append("the SystemVerilog reader (slang) rejected the sources, so the "
                             "built-in Verilog reader was used; run with --frontend slang "
                             "to see its messages")
            return out, notes
        err = _errors(proc)
        missing = ("No such command" in err or "Can't load module" in err
                   or "Can't guess frontend" in err)
        if name == "slang" and missing:
            continue                      # no slang plugin here: try the next option
        if name == "slang":
            slang_failed = True
        errors.append((name, err))
    # When the SystemVerilog reader ran, its messages are the useful ones; the
    # Verilog reader mostly fails on syntax it does not support.
    shown = [e for e in errors if e[0] == "slang"] or errors
    text = "\n".join(err for _, err in shown)
    if "unknown module" in text:
        text += ("\nhint: add the source file that defines the missing module, or an empty "
                 "module with the same ports to treat it as a black box")
    raise FrontendError("Yosys could not read the design", text)
