"""Text, JSON and SARIF output."""
from __future__ import annotations

import json
import textwrap
from collections import defaultdict
from typing import Dict, List

from . import __version__
from .analysis import ERROR, INFO, RULES, WARNING, Finding, Result

_LABEL = {ERROR: "error", WARNING: "warning", INFO: "note"}
_COLOR = {ERROR: "\033[31m", WARNING: "\033[33m", INFO: "\033[36m"}
_STATUS_COLOR = {"synchronized": "\033[32m", "gray": "\033[32m", "qualified": "\033[36m",
                 "violation": "\033[31m"}
_RESET, _BOLD, _DIM = "\033[0m", "\033[1m", "\033[2m"


def counts(findings: List[Finding]) -> Dict[str, int]:
    c = {ERROR: 0, WARNING: 0, INFO: 0, "waived": 0}
    for f in findings:
        if f.waived:
            c["waived"] += 1
        else:
            c[f.severity] += 1
    return c


def failed(findings: List[Finding], fail_on: str) -> bool:
    c = counts(findings)
    if fail_on == "never":
        return False
    if fail_on == "error":
        return c[ERROR] > 0
    if fail_on == "warning":
        return c[ERROR] + c[WARNING] > 0
    return c[ERROR] + c[WARNING] + c[INFO] > 0


def text_report(res: Result, color: bool = False, fail_on: str = "error",
                show_waived: bool = False, width: int = 96) -> str:
    def paint(s: str, code: str) -> str:
        return f"{code}{s}{_RESET}" if color else s

    out: List[str] = []
    st = res.stats
    out.append(paint(f"clockcross {__version__}", _BOLD) +
               f"  top: {res.top}  ({st['cells']} cells, {st['storage_bits']} storage bits)")
    out.append("")

    out.append(paint(f"Clock domains ({len(res.domains)})", _BOLD))
    if not res.domains:
        out.append("  none found")
    nw = max([len(n) for n in res.domains] + [4])
    for name in sorted(res.domains):
        d = res.domains[name]
        parts = [f"{d['flops']} flop bits"]
        if d["latches"]:
            parts.append(f"{d['latches']} latch bits")
        if d["memory_ports"]:
            parts.append(f"{d['memory_ports']} memory ports")
        line = f"  {name:<{nw}}  {', '.join(parts)}"
        if d["derived_clocks"]:
            shown = d["derived_clocks"][:4]
            more = len(d["derived_clocks"]) - len(shown)
            line += "  via " + ", ".join(shown) + (f" (+{more})" if more > 0 else "")
        out.append(line)
    out.append("")

    out.append(paint(f"Crossings ({len(res.crossings)})", _BOLD))
    if not res.crossings:
        out.append("  none")
    pairs = defaultdict(list)
    for c in res.crossings:
        pairs[(c.src_domain, c.dst_domain)].append(c)
    for (sd, dd) in sorted(pairs):
        cs = pairs[(sd, dd)]
        bad = sum(1 for c in cs if c.status == "violation")
        out.append(f"  {sd} -> {dd}" + (paint(f"  {bad} violation(s)", _COLOR[ERROR]) if bad else ""))
        sw = min(max(len(c.src) for c in cs), 38)
        dw = min(max(len(c.dst) for c in cs), 38)
        for c in sorted(cs, key=lambda c: (c.status != "violation", c.src, c.dst)):
            status = paint(f"{c.status:<12}", _STATUS_COLOR.get(c.status, ""))
            out.append(f"    {c.src:<{sw}}  ->  {c.dst:<{dw}}  {status}  {c.detail}")
    out.append("")

    c = counts(res.findings)
    active = [f for f in res.findings if not f.waived]
    out.append(paint(f"Findings: {c[ERROR]} error(s), {c[WARNING]} warning(s), {c[INFO]} note(s)"
                     + (f", {c['waived']} waived" if c["waived"] else ""), _BOLD))
    shown = res.findings if show_waived else active
    for f in shown:
        label = _LABEL[f.severity] + (" (waived)" if f.waived else "")
        head = f"  {paint(label, _COLOR[f.severity])}  {paint(f.rule, _BOLD)}"
        where = f.dst_loc or f.src_loc
        if where:
            head += f"  {where}"
        out.append("")
        out.append(head)
        for line in textwrap.wrap(f.message, width=width - 4):
            out.append("    " + line)
        if f.src_loc and f.dst_loc and f.src_loc != f.dst_loc:
            out.append(paint(f"    from {f.src_loc}", _DIM))
        if f.waived:
            out.append(paint(f"    waived: {f.waive_reason}", _DIM))
    out.append("")

    if res.notes:
        out.append(paint("Notes", _BOLD))
        for n in res.notes:
            for k, line in enumerate(textwrap.wrap(n, width=width - 4)):
                out.append(("  - " if k == 0 else "    ") + line)
        out.append("")

    if failed(res.findings, fail_on):
        out.append(paint("FAIL", _COLOR[ERROR] + _BOLD))
    else:
        out.append(paint("PASS", "\033[32m" + _BOLD))
    return "\n".join(out) + "\n"


def json_report(res: Result, fail_on: str = "error") -> str:
    doc = {
        "tool": "clockcross",
        "version": __version__,
        "top": res.top,
        "passed": not failed(res.findings, fail_on),
        "summary": counts(res.findings),
        "stats": res.stats,
        "domains": res.domains,
        "crossings": [vars(c) for c in res.crossings],
        "findings": [f.to_dict() for f in res.findings],
        "notes": res.notes,
    }
    return json.dumps(doc, indent=2) + "\n"


def _sarif_location(loc: str):
    if not loc or ":" not in loc:
        return None
    path, _, line = loc.rpartition(":")
    try:
        n = int(line)
    except ValueError:
        return None
    return {"physicalLocation": {"artifactLocation": {"uri": path.replace("\\", "/")},
                                 "region": {"startLine": max(1, n)}}}


def sarif_report(res: Result) -> str:
    """SARIF 2.1.0, the format GitHub code scanning reads."""
    level = {ERROR: "error", WARNING: "warning", INFO: "note"}
    rules = [{"id": rid, "shortDescription": {"text": text},
              "defaultConfiguration": {"level": level[sev]}}
             for rid, (sev, text) in RULES.items()]
    results = []
    for f in res.findings:
        r = {"ruleId": f.rule, "level": level[f.severity],
             "message": {"text": f.message},
             "partialFingerprints": {"clockcross/id": f.id}}
        loc = _sarif_location(f.dst_loc) or _sarif_location(f.src_loc)
        if loc:
            r["locations"] = [loc]
        related = _sarif_location(f.src_loc)
        if related and f.src_loc != f.dst_loc:
            related["message"] = {"text": "source of the crossing"}
            r["relatedLocations"] = [related]
        if f.waived:
            r["suppressions"] = [{"kind": "external", "justification": f.waive_reason}]
        results.append(r)
    doc = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [{"tool": {"driver": {"name": "clockcross", "version": __version__,
                                      "rules": rules}},
                  "results": results}],
    }
    return json.dumps(doc, indent=2) + "\n"
