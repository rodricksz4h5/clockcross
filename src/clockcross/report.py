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
                 "declared": "\033[32m", "violation": "\033[31m"}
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


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n - 3] + "..."


def _dst(c) -> str:
    return c.dst if c.dst_count <= 1 else f"{c.dst} (+{c.dst_count - 1} more)"


def hints(findings: List[Finding], limit: int = 5) -> List[str]:
    """Point at the few signals behind most errors.  Long reports usually
    come from a handful of configuration registers or one missing constraint."""
    by_src: Dict[str, int] = defaultdict(int)
    for f in findings:
        if f.waived or f.rule not in ("CDC-UNSYNC", "CDC-GLITCH"):
            continue
        for s in f.sources:
            by_src[s] += 1
    top = sorted(((n, s) for s, n in by_src.items() if n >= 3), key=lambda x: (-x[0], x[1]))
    if not top:
        return []
    out = ["Most errors start from a few signals. If one of them only changes while the "
           "receiving logic is idle (a configuration register, a mode pin), declare it static "
           "and its crossings are no longer reported:"]
    for n, s in top[:limit]:
        out.append(f"    --static '{s}'   ({n} errors)")
    if len(top) > limit:
        out.append(f"    and {len(top) - limit} more signal(s) with 3 or more errors each")
    return out


def text_report(res: Result, color: bool = False, fail_on: str = "error",
                show_waived: bool = False, width: int = 96,
                all_crossings: bool = False) -> str:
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

    def crossing_table(title: str, crossings) -> None:
        out.append(paint(f"{title} ({len(crossings)})", _BOLD))
        if not crossings:
            out.append("  none")
        pairs = defaultdict(list)
        for c in crossings:
            pairs[(c.src_domain, c.dst_domain)].append(c)
        full = all_crossings or len(crossings) <= 40
        for (sd, dd) in sorted(pairs):
            cs = pairs[(sd, dd)]
            tally: Dict[str, int] = defaultdict(int)
            for c in cs:
                tally[c.status] += 1
            summary = ", ".join(
                paint(f"{tally[k]} {k}", _STATUS_COLOR[k] if k == "violation" else "")
                for k in ("violation", "synchronized", "gray", "qualified", "declared")
                if tally[k])
            out.append(f"  {sd} -> {dd}  ({summary})")
            if not full:
                continue
            sw = min(max(len(c.src) for c in cs), 40)
            dw = min(max(len(_dst(c)) for c in cs), 40)
            for c in sorted(cs, key=lambda c: (c.status != "violation", c.src, c.dst)):
                status = paint(f"{c.status:<12}", _STATUS_COLOR.get(c.status, ""))
                out.append(f"    {_clip(c.src, 40):<{sw}}  ->  {_clip(_dst(c), 40):<{dw}}  "
                           f"{status}  {c.detail}".rstrip())
        if not full:
            out.append("  (--crossings lists every crossing)")
        out.append("")

    crossing_table("Crossings", res.crossings)

    if res.reset_domains:
        out.append(paint(f"Reset domains ({len(res.reset_domains)})", _BOLD))
        rw = max(len(n) for n in res.reset_domains)
        for name in sorted(res.reset_domains):
            d = res.reset_domains[name]
            out.append(f"  {name:<{rw}}  {d['flops']} flop bits in {', '.join(d['clocks'])}")
        out.append("")
        if res.reset_crossings:
            crossing_table("Reset crossings", res.reset_crossings)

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

    hs = hints(res.findings)
    if hs:
        out.append(paint("Hints", _BOLD))
        for line in textwrap.wrap(hs[0], width=width - 2):
            out.append("  " + line)
        out.extend(hs[1:])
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
        "crossings": [c.to_dict() for c in res.crossings],
        "reset_domains": res.reset_domains,
        "reset_crossings": [c.to_dict() for c in res.reset_crossings],
        "hints": hints(res.findings),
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
