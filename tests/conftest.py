import hashlib
import os

import pytest

from clockcross.analysis import Options, analyze
from clockcross.frontend import Sources, synthesize
from clockcross.netlist import load

HERE = os.path.dirname(os.path.abspath(__file__))
DESIGNS = os.path.join(HERE, "designs")
CACHE = os.path.join(HERE, ".netlists")


def netlist_path(files, top, frontend="auto", parameters=None):
    """Synthesize once per (sources, top) and reuse the JSON between runs."""
    paths = [os.path.join(DESIGNS, f) for f in files]
    h = hashlib.sha256()
    for p in paths:
        with open(p, "rb") as fh:
            h.update(fh.read())
    h.update(repr((top, frontend, sorted((parameters or {}).items()))).encode())
    work = os.path.join(CACHE, f"{top}-{h.hexdigest()[:12]}")
    out = os.path.join(work, "out.json")
    if not os.path.isfile(out):
        synthesize(Sources(files=paths, top=top, frontend=frontend,
                           parameters=parameters or {}), keep_dir=work)
    return out


@pytest.fixture(scope="session")
def check():
    def run(files, top, frontend="auto", parameters=None, **opts):
        if isinstance(files, str):
            files = [files]
        o = Options(**opts)
        return analyze(load(netlist_path(files, top, frontend, parameters), top), o)
    return run


def rules(result, min_severity="warning"):
    order = {"error": 0, "warning": 1, "info": 2}
    lim = order[min_severity]
    return sorted({f.rule for f in result.findings if order[f.severity] <= lim})
