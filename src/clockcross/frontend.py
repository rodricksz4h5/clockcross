"""Turn Verilog / SystemVerilog sources into a flattened Yosys JSON netlist."""
from __future__ import annotations

import dataclasses
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Set, Tuple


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
    timeout: int = 1800             # seconds for all Yosys runs of one read
    # Follow Git symbolic-link stubs (a small file holding a link target).
    resolve_links: bool = True
    # Run Yosys with a minimal environment, no stdin, and its temporary files
    # inside the work directory (for callers that pass untrusted arguments).
    isolated: bool = False
    # For an isolated run: the files Yosys may see (default: design_reads).
    reads: Optional[List[str]] = None


def _which_on_path(name: str) -> Optional[str]:
    """shutil.which over absolute PATH entries only.

    On Windows shutil.which also looks in the current directory first, so a
    yosys.exe in whatever directory the caller runs from would be executed.
    """
    dirs = [d for d in os.environ.get("PATH", "").split(os.pathsep)
            if d and os.path.isabs(d)]
    exe = shutil.which(name, path=os.pathsep.join(dirs)) if dirs else None
    return os.path.abspath(exe) if exe and os.path.isabs(exe) else None


def yosys_command() -> List[str]:
    """Native Yosys if present, otherwise the WebAssembly build from PyPI.

    An isolated run always uses the WebAssembly build: it is the one that can
    be confined to the work directory.
    """
    if _SANDBOX.get():
        return _yowasp_command()
    env = os.environ.get("CLOCKCROSS_YOSYS")
    if env:
        if not os.path.isabs(env):
            raise FrontendError(f"CLOCKCROSS_YOSYS must be an absolute path, not '{env}'")
        return [env]
    exe = _which_on_path("yosys")
    if exe:
        return [exe]
    return _yowasp_command()


def _yowasp_command() -> List[str]:
    try:
        import yowasp_yosys  # noqa: F401
    except ImportError:
        raise FrontendError(
            "Yosys not found. Install it (https://github.com/YosysHQ/yosys) or run "
            "'pip install yowasp-yosys' for a build that needs no setup.")
    return [sys.executable, "-c", "import yowasp_yosys; yowasp_yosys._run_yosys_argv()"]


_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_DEFINITION = re.compile(
    r"\b(?:module|macromodule|package|interface|program|primitive)\s+"
    r"(?:static\s+|automatic\s+)?([A-Za-z_][A-Za-z0-9_$]*)")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_RELAXABLE = re.compile(r"ERROR:.*\[-W([a-z0-9-]+)\]")
_INCLUDE = re.compile(r'`include\s*(?:"([^"\n]*)"|<([^>\n]*)>|(`?[A-Za-z_][A-Za-z0-9_$]*))')
_READMEM = re.compile(r'\$readmem[hb]\s*\(\s*"([^"\n]*)"')
_STRING = re.compile(r'"([^"\n]{1,4096})"')
MAX_DESIGN_READS = 20000


def design_reads(files: List[str], include_dirs: List[str],
                 admit: Optional[Callable[[str], object]] = None,
                 max_bytes: Optional[int] = None) -> List[str]:
    """Every file the readers can open for these sources.

    That is the sources, the files they `include (resolved as the Verilog
    readers do: an absolute path, else next to the including file, else in an
    include directory; followed recursively) and memory files named by literal
    $readmemh/$readmemb paths. Every candidate that exists is listed, so the
    list covers whichever one a reader picks. An include whose name comes from
    a macro cannot be resolved without preprocessing and is refused.

    ``admit`` is called with each file before it is opened and may raise to
    refuse it; ``max_bytes`` refuses larger files.
    """
    out: List[str] = []
    seen: Set[str] = set()
    work = [os.path.abspath(f) for f in files]

    def add(path: str) -> bool:
        key = os.path.normcase(os.path.abspath(path))
        if key in seen:
            return False
        if len(seen) >= MAX_DESIGN_READS:
            raise FrontendError(f"the design reads more than {MAX_DESIGN_READS} files")
        if admit is not None:
            admit(os.path.abspath(path))
        if max_bytes is not None and os.path.getsize(path) > max_bytes:
            raise FrontendError(f"{path} is larger than {max_bytes} bytes")
        seen.add(key)
        out.append(os.path.abspath(path))
        return True

    def candidates(name: str, here: str, search: List[str]) -> List[str]:
        if os.path.isabs(name):
            return [name] if os.path.isfile(name) else []
        return [p for p in (os.path.join(d, name) for d in [here] + search) if os.path.isfile(p)]

    scanned: Set[str] = set()
    while work:
        f = work.pop(0)
        add(f)
        # A file first met as a string literal is listed but not scanned; it is
        # scanned when it turns up as a source or an include.
        key = os.path.normcase(f)
        if key in scanned:
            continue
        scanned.add(key)
        try:
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                text = _COMMENT.sub(" ", fh.read())
        except OSError:
            continue
        here = os.path.dirname(f)
        for quoted, angled, macro in _INCLUDE.findall(text):
            if macro:
                raise FrontendError(
                    f"{f}: `include {macro} names its file through a macro, which is not supported")
            work += [os.path.abspath(p) for p in candidates(quoted or angled, here, include_dirs)]
        # A memory file may be named through a parameter, so every string
        # literal that names an existing file counts as a file the design reads.
        for name in _READMEM.findall(text) + _STRING.findall(text):
            if name.strip():
                for p in candidates(name, here, []):
                    add(p)
    return out


def resolve_link_stubs(files: List[str]) -> List[str]:
    """Replace checked-out symbolic links by the files they point at.

    On Windows, Git writes a symbolic link as a small text file holding the
    link target.  Such a file is not source code and would stop the reader."""
    out: List[str] = []
    for f in files:
        target = None
        try:
            if os.path.getsize(f) <= 260:
                with open(f, "r", encoding="utf-8", errors="replace") as fh:
                    text = fh.read().strip()
                if text and not any(c.isspace() for c in text):
                    cand = os.path.normpath(os.path.join(os.path.dirname(f), text))
                    if os.path.isfile(cand):
                        target = cand
        except OSError:
            pass
        f = target or f
        if all(os.path.normcase(os.path.abspath(f)) != os.path.normcase(os.path.abspath(g))
               for g in out):
            out.append(f)
    return out


def prune_sources(files: List[str], top: str) -> List[str]:
    """Keep only the files the top module can reach.

    People point the tool at a whole source directory.  Unrelated files in it
    may not even compile on their own (vendor primitives, other targets), and
    one such file would stop the run.  A file is kept if it defines a module,
    package or interface whose name appears anywhere in a file already kept;
    that over-approximates the real hierarchy, so nothing needed is dropped
    unless a name is built by a macro, in which case the caller retries with
    every file.  Files that define nothing (macros, typedefs) are always kept.
    """
    if len(files) < 2:
        return list(files)
    defines: Dict[str, Set[str]] = {}
    idents: Dict[str, Set[str]] = {}
    owner: Dict[str, List[str]] = {}
    for f in files:
        try:
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                text = _COMMENT.sub(" ", fh.read())
        except OSError:
            return list(files)
        defines[f] = set(_DEFINITION.findall(text))
        idents[f] = set(_IDENT.findall(text))
        for name in defines[f]:
            owner.setdefault(name, []).append(f)
    if top not in owner:
        return list(files)
    keep: Set[str] = {f for f in files if not defines[f]}
    work = list(owner[top]) + list(keep)
    keep.update(owner[top])
    while work:
        f = work.pop()
        for name in idents[f]:
            for g in owner.get(name, ()):
                if g not in keep:
                    keep.add(g)
                    work.append(g)
    return [f for f in files if f in keep]


_GUEST_ROOT = "/work"


class _Sandbox:
    """A copy of the admitted files inside the work directory.

    An isolated run gives the WebAssembly Yosys this directory and nothing
    else, so a file the sources reach in a way design_reads did not foresee
    (a stringified macro include, a computed $readmemh path) does not exist
    for Yosys rather than being read.
    """

    def __init__(self, workdir: str, reads: List[str], include_dirs: List[str]):
        self.prefixes: Dict[str, str] = {}      # guest prefix -> host prefix
        for p in reads:
            dst = os.path.join(workdir, *self._rel(p).split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(p, dst)
        for d in include_dirs:
            os.makedirs(os.path.join(workdir, *self._rel(d).split("/")), exist_ok=True)

    def _rel(self, host: str) -> str:
        drive, rest = os.path.splitdrive(os.path.abspath(host))
        drive = drive.replace("\\", "/")
        root = drive.strip("/").replace(":", "") or "root"
        host_root = drive + "/" if drive else "/"
        # Yosys writes source locations without the leading "/".
        self.prefixes[f"{_GUEST_ROOT}/fs/{root}/"] = host_root
        self.prefixes[f"{_GUEST_ROOT.lstrip('/')}/fs/{root}/"] = host_root
        return f"fs/{root}/" + rest.replace("\\", "/").lstrip("/")

    def guest(self, host: str) -> str:
        return f"{_GUEST_ROOT}/{self._rel(host)}".rstrip("/")

    def host_text(self, text: str) -> str:
        for guest, host in sorted(self.prefixes.items(), key=lambda kv: -len(kv[0])):
            text = text.replace(guest, host)
        return text


_SANDBOX: "ContextVar[Optional[_Sandbox]]" = ContextVar("clockcross_sandbox", default=None)


def _work(name: str) -> str:
    """A file in the work directory, as Yosys must name it."""
    return f"{_GUEST_ROOT}/{name}" if _SANDBOX.get() else name


def _fwd(path: str) -> str:
    sandbox = _SANDBOX.get()
    if sandbox:
        return sandbox.guest(path)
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
        f"write_json {_work('out.json')}",
    ]


def _slang_script(src: Sources, workdir: str, plugin: bool,
                  files: Optional[List[str]] = None,
                  relax: Tuple[str, ...] = ()) -> List[str]:
    lines = []
    for d in src.include_dirs:
        lines.append(f"-I {_q(d)}")
    # Quoted, so a single quote (8'hFF) or "#" in a value is not read as a
    # quote or a comment by the command-file reader.
    for k, v in src.defines.items():
        lines.append(f'-D "{k}={v}"' if v not in ("", None) else f"-D {k}")
    for k, v in src.parameters.items():
        lines.append(f'-G "{k}={v}"')
    for f in (files if files is not None else src.files):
        lines.append(_q(f))
    with open(os.path.join(workdir, "files.f"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    cmd = f"read_slang --threads 1 --top {src.top}"
    if src.allow_blackboxes:
        cmd += " --empty-blackboxes"
    for name in relax:
        cmd += f" -Wno-{name}"
    cmd += f" -f {_work('files.f')}"
    script = (["plugin -i slang"] if plugin else []) + [cmd] + _tail_script(src.top)
    return script


def _verilog_script(src: Sources, files: Optional[List[str]] = None) -> List[str]:
    # -defer: elaborate a module only when the hierarchy instantiates it
    opts = "-sv -defer"
    for k, v in src.defines.items():
        opts += f" -D{k}={v}" if v not in ("", None) else f" -D{k}"
    # read_verilog keeps quotes in an -I argument as part of the directory
    # name, so the path goes unquoted and cannot hold whitespace.
    for d in src.include_dirs:
        path = _fwd(d)
        if any(c.isspace() for c in path):
            raise FrontendError(f"the Verilog reader cannot use include directory '{d}' because "
                                "it contains whitespace; use the slang reader")
        opts += f" -I{path}"
    script = [f"read_verilog {opts} {_q(f)}" for f in (files if files is not None else src.files)]
    for k, v in src.parameters.items():
        script.append(f"chparam -set {k} {v} {src.top}")
    return script + _tail_script(src.top)


# What Yosys, and the Python that runs the WebAssembly build, need from the
# environment; anything else (tokens, keys) stays out of an isolated run.
_ISOLATED_ENV = ("PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC",
                 "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "XDG_CACHE_HOME",
                 "LANG", "LC_ALL", "PYTHONHOME", "PYTHONPATH", "YOWASP_CACHE_DIR",
                 # platform.machine() reads these on Windows before Python 3.12, and
                 # wasmtime refuses to start when it cannot name the architecture.
                 "PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432")


def _isolated_env(workdir: str) -> Dict[str, str]:
    env = {k: os.environ[k] for k in _ISOLATED_ENV if k in os.environ}
    tmp = os.path.join(workdir, "tmp")
    os.makedirs(tmp, exist_ok=True)
    env.update(TMP=tmp, TEMP=tmp, TMPDIR=tmp)
    if _SANDBOX.get():
        # The work directory is the current directory of the run and the only
        # directory mounted (YOWASP_MOUNT entries are split at ":", so a
        # Windows drive path cannot be named there).
        env["YOWASP_MOUNT"] = f"{_GUEST_ROOT}=."
    return env


def _run(script: List[str], workdir: str, timeout: float,
         isolated: bool = False) -> subprocess.CompletedProcess:
    with open(os.path.join(workdir, "run.ys"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(script) + "\n")
    out = os.path.join(workdir, "out.json")
    if os.path.exists(out):
        os.remove(out)
    try:
        return subprocess.run(yosys_command() + ["-q", "-s", _work("run.ys")], cwd=workdir,
                              capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace",
                              stdin=subprocess.DEVNULL,
                              env=_isolated_env(workdir) if isolated else None)
    except subprocess.TimeoutExpired:
        raise FrontendError(f"Yosys did not finish within {int(timeout)} s")


def _errors(proc: subprocess.CompletedProcess) -> str:
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    keep = [l for l in text.splitlines()
            if l.strip() and "Preparing to run" not in l]
    marked = [l for l in keep if "error" in l.lower()]
    return "\n".join((marked or keep)[-25:])


_SCRIPT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*\Z")
_DEFINE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# Yosys splits a script line into commands at ";" and tokens at whitespace and
# double quotes, so a value holding any of them could add its own commands.
# slang expands $VAR, ${VAR} and $(VAR) in the command file that carries the
# defines and paths, so "$" is refused there too.
_SCRIPT_VALUE = re.compile(r"[^\s;\"$\x00-\x1f\x7f]*\Z")
_SCRIPT_PATH = re.compile(r"[^;\"$\x00-\x1f\x7f]+\Z")


def check_script_inputs(src: Sources, paths: Optional[List[str]] = None) -> None:
    """Refuse names, values and paths that cannot be written into a Yosys script verbatim."""
    if not _SCRIPT_NAME.match(src.top):
        raise FrontendError(f"top module '{src.top}' is not a plain identifier")
    for kind, items in (("define", src.defines), ("parameter", src.parameters)):
        for k, v in items.items():
            if not _DEFINE_NAME.match(k):
                raise FrontendError(f"{kind} name '{k}' is not a plain identifier")
            if v is not None and not _SCRIPT_VALUE.match(str(v)):
                raise FrontendError(
                    f"{kind} {k}: value '{v}' contains whitespace, ';', '\"', '$' "
                    "or a control character")
    for path in list(src.include_dirs) + list(paths if paths is not None else src.files):
        if not _SCRIPT_PATH.match(os.path.abspath(path)):
            raise FrontendError(f"path '{path}' contains ';', '\"', '$' or a control character")


def _hidden_by_yowasp_tmp(src: Sources) -> bool:
    if os.name == "nt":
        return False
    paths = [os.path.abspath(p) for p in list(src.files) + list(src.include_dirs)]
    if not any(p == "/tmp" or p.startswith("/tmp/") for p in paths):
        return False
    return yosys_command() == _yowasp_command()


def synthesize(src: Sources, keep_dir: Optional[str] = None) -> Tuple[str, List[str]]:
    """Run Yosys; return the path of the JSON netlist and notes for the report."""
    check_script_inputs(src)
    for f in src.files:
        if not os.path.isfile(f):
            raise FrontendError(f"source file not found: {f}")
    workdir = keep_dir or tempfile.mkdtemp(prefix="clockcross_")
    os.makedirs(workdir, exist_ok=True)
    if not src.isolated and _hidden_by_yowasp_tmp(src):
        # The WebAssembly build mounts its own temporary directory at /tmp, which
        # hides a design kept there; reading it through copies works around that.
        src = dataclasses.replace(src, isolated=True)
    if not src.isolated:
        return _synthesize(src, workdir)
    reads = list(src.reads) if src.reads is not None else design_reads(src.files, src.include_dirs)
    sandbox = _Sandbox(workdir, list(dict.fromkeys(list(src.files) + reads)), src.include_dirs)
    token = _SANDBOX.set(sandbox)
    try:
        out, notes = _synthesize(src, workdir)
    except FrontendError as exc:
        raise FrontendError(sandbox.host_text(str(exc)), sandbox.host_text(exc.log)) from None
    finally:
        _SANDBOX.reset(token)
    # Source locations in the netlist name the copies; point them at the originals.
    with open(out, "r", encoding="utf-8") as fh:
        text = sandbox.host_text(fh.read())
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(text)
    return out, [sandbox.host_text(n) for n in notes]


def _synthesize(src: Sources, workdir: str) -> Tuple[str, List[str]]:
    out = os.path.join(workdir, "out.json")
    deadline = time.monotonic() + src.timeout

    def run(script: List[str]) -> subprocess.CompletedProcess:
        left = deadline - time.monotonic()
        if left <= 0:
            raise FrontendError(f"Yosys did not finish within {src.timeout} s")
        return _run(script, workdir, left, src.isolated)

    if src.frontend not in ("auto", "slang", "verilog"):
        raise FrontendError(f"unknown frontend '{src.frontend}'")
    all_files = resolve_link_stubs(src.files) if src.resolve_links else list(src.files)
    check_script_inputs(src, all_files)
    needed = prune_sources(all_files, src.top)
    file_sets = [needed] if len(needed) == len(all_files) else [needed, all_files]

    def ok(proc: subprocess.CompletedProcess) -> bool:
        return proc.returncode == 0 and os.path.isfile(out)

    slang_error = ""
    slang_mode = "builtin"              # builtin -> plugin -> none
    if src.frontend in ("auto", "slang"):
        for fs in file_sets:
            relax: List[str] = []
            while slang_mode != "none":
                proc = run(_slang_script(src, workdir, slang_mode == "plugin", fs, tuple(relax)))
                if ok(proc):
                    notes = []
                    if relax:
                        notes.append("the SystemVerilog reader reported errors that other tools "
                                     "accept, and they were ignored: " + ", ".join(relax))
                    return out, notes
                err = _errors(proc)
                if ("No such command" in err or "Can't load module" in err
                        or "Can't guess frontend" in err):
                    slang_mode = "plugin" if slang_mode == "builtin" else "none"
                    continue
                slang_error = slang_error or err    # keep the pruned run's messages
                # Older Verilog often trips strict checks that simulators let
                # through (out-of-range selects in unused branches and so on).
                # Those errors name a switch; turn each off once and retry.
                named = [n for n in _RELAXABLE.findall(err) if n not in relax]
                if named and len(relax) < 8:
                    relax += sorted(set(named))
                    continue
                break
            if slang_mode == "none":
                break
        if slang_mode == "none" and src.frontend == "slang":
            raise FrontendError("this Yosys has no slang plugin; install yowasp-yosys or "
                                "yosys-slang, or use --frontend verilog")

    verilog_error = ""
    if src.frontend in ("auto", "verilog"):
        try:
            script = _verilog_script(src, needed)
        except FrontendError as exc:
            if src.frontend == "verilog":
                raise
            raise FrontendError("Yosys could not read the design",
                                slang_error or str(exc)) from None
        proc = run(script)
        if ok(proc):
            notes = []
            if slang_error:
                notes.append("the SystemVerilog reader (slang) rejected the sources, so the "
                             "built-in Verilog reader was used; run with --frontend slang "
                             "to see its messages")
            return out, notes
        verilog_error = _errors(proc)

    # When the SystemVerilog reader ran, its messages are the useful ones; the
    # Verilog reader mostly fails on syntax it does not support.
    text = slang_error or verilog_error
    if "unknown module" in text:
        text += ("\nhint: add the source file that defines the missing module, or an empty "
                 "module with the same ports to treat it as a black box")
    raise FrontendError("Yosys could not read the design", text)
