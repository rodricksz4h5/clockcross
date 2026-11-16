"""Command line entry point."""
from __future__ import annotations

import argparse
import glob
import os
import sys
from typing import List, Optional

from . import __version__
from .analysis import RULES, analyze
from .config import Config, ConfigError, apply_waivers, load_config
from .frontend import FrontendError, Sources, synthesize
from .netlist import NetlistError, load
from .report import failed, json_report, sarif_report, text_report
from .sdc import SdcError, load_sdc


def _kv(items: List[str], what: str) -> dict:
    out = {}
    for it in items or []:
        k, sep, v = it.partition("=")
        if not k:
            raise ConfigError(f"bad {what} '{it}'")
        out[k] = v if sep else ""
    return out


def _expand(files: List[str]) -> List[str]:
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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="clockcross",
        description="Find unsafe clock-domain and reset-domain crossings in Verilog and "
                    "SystemVerilog designs.")
    p.add_argument("files", nargs="*",
                   help="Verilog/SystemVerilog sources, or one Yosys JSON netlist (.json)")
    p.add_argument("-t", "--top", help="top module")
    p.add_argument("-c", "--config", help="project file (default: clockcross.toml if present)")
    p.add_argument("-I", dest="include", action="append", default=[], metavar="DIR",
                   help="include directory (repeatable)")
    p.add_argument("-D", dest="define", action="append", default=[], metavar="NAME[=VALUE]",
                   help="preprocessor define (repeatable)")
    p.add_argument("-G", dest="param", action="append", default=[], metavar="NAME=VALUE",
                   help="top-level parameter override (repeatable)")
    p.add_argument("--frontend", choices=["auto", "slang", "verilog"],
                   help="Yosys reader: slang (full SystemVerilog) or the built-in Verilog one")
    p.add_argument("--sdc", action="append", default=[], metavar="FILE",
                   help="SDC constraints: clocks, clock groups, input delays, case analysis")
    p.add_argument("--clock", action="append", default=[], metavar="NAME=NET",
                   help="declare a clock on a net (repeatable)")
    p.add_argument("--sync", action="append", default=[], metavar="CLK,CLK,...",
                   help="clocks that are synchronous to each other (repeatable)")
    p.add_argument("--input", action="append", default=[], metavar="PORT=CLOCK",
                   help="clock an input port is synchronous to; PORT may be a glob")
    p.add_argument("--reset", action="append", default=[], metavar="PORT=CLOCK",
                   help="clock a reset input is released synchronously to")
    p.add_argument("--reset-order", action="append", default=[], metavar="RST,RST,...",
                   help="resets from the outermost in: when one asserts, those after it "
                        "are asserted too (repeatable)")
    p.add_argument("--reset-group", action="append", default=[], metavar="RST,RST,...",
                   help="resets that always assert together (repeatable)")
    p.add_argument("--quiet-reset", action="append", default=[], metavar="RST",
                   help="a reset that only asserts while the clock of its logic is stopped")
    p.add_argument("--const", action="append", default=[], metavar="NET=VALUE",
                   help="tie a net to a value, e.g. a test-mode select (0x.. for a bus)")
    p.add_argument("--static", action="append", default=[], metavar="GLOB",
                   help="signals that never change while the design runs")
    p.add_argument("--min-stages", type=int, help="flops required in a synchronizer (default 2)")
    p.add_argument("-f", "--format", choices=["text", "json", "sarif"], default="text")
    p.add_argument("-o", "--output", help="write the report to a file")
    p.add_argument("--fail-on", choices=["error", "warning", "info", "never"],
                   help="lowest severity that makes the exit code 1 (default error)")
    p.add_argument("--show-waived", action="store_true", help="list waived findings too")
    p.add_argument("--crossings", action="store_true",
                   help="list every crossing even when there are many")
    p.add_argument("--no-color", action="store_true")
    p.add_argument("--keep", metavar="DIR", help="keep the Yosys script, log and netlist here")
    p.add_argument("--rules", action="store_true", help="list the rules and exit")
    p.add_argument("--version", action="version", version=f"clockcross {__version__}")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.rules:
        for rid, (sev, text) in RULES.items():
            print(f"{rid:<14} {sev:<8} {text}")
        return 0
    try:
        cfg_path = args.config
        if not cfg_path and os.path.isfile("clockcross.toml"):
            cfg_path = "clockcross.toml"
        cfg = load_config(cfg_path) if cfg_path else Config()

        files = _expand(args.files or cfg.files)
        if not files:
            build_parser().print_usage(sys.stderr)
            print("clockcross: no input files", file=sys.stderr)
            return 2
        top = args.top or cfg.top
        o = cfg.options
        sdc_notes: List[str] = []
        for path in ([cfg.sdc] if cfg.sdc else []) + args.sdc:
            sdc = load_sdc(path)
            o.clocks.update(sdc.clocks)
            o.sdc_clocks |= set(sdc.clocks)
            o.async_pairs |= sdc.async_pairs
            o.exclusive_pairs |= sdc.exclusive_pairs
            o.inputs.update(sdc.inputs)
            o.constants.update(sdc.constants)
            sdc_notes += sdc.notes
        o.clocks.update(_kv(args.clock, "--clock"))
        o.inputs.update(_kv(args.input, "--input"))
        o.resets.update(_kv(args.reset, "--reset"))
        for k, v in _kv(args.const, "--const").items():
            try:
                o.constants[k] = int(v, 0)
            except ValueError:
                raise ConfigError(f"--const {k}: '{v}' is not a number")
        o.synchronous += [[c.strip() for c in g.split(",") if c.strip()] for g in args.sync]
        o.static += args.static
        o.quiet_resets += args.quiet_reset
        for flag, given, into in (("--reset-order", args.reset_order, o.reset_order),
                                  ("--reset-group", args.reset_group, o.reset_groups)):
            for g in given:
                names = [c.strip() for c in g.split(",") if c.strip()]
                if len(names) < 2:
                    raise ConfigError(f"{flag} {g}: give two or more resets")
                into.append(names)
        if args.min_stages:
            o.min_stages = args.min_stages
        fail_on = args.fail_on or cfg.fail_on

        front_notes: List[str] = []
        if len(files) == 1 and files[0].lower().endswith(".json"):
            netlist_path = files[0]
        else:
            if not top:
                print("clockcross: --top is required when reading source files", file=sys.stderr)
                return 2
            defines = dict(cfg.defines)
            defines.update(_kv(args.define, "-D"))
            params = dict(cfg.parameters)
            params.update(_kv(args.param, "-G"))
            src = Sources(files=files, top=top, include_dirs=cfg.include_dirs + args.include,
                          defines=defines, parameters=params,
                          frontend=args.frontend or cfg.frontend)
            netlist_path, front_notes = synthesize(src, keep_dir=args.keep)

        res = analyze(load(netlist_path, top), o)
        res.notes += front_notes + sdc_notes
        res.notes += apply_waivers(res.findings, cfg.waivers)
    except FrontendError as e:
        print(f"clockcross: {e}", file=sys.stderr)
        if e.log:
            print(e.log, file=sys.stderr)
        return 2
    except (ConfigError, NetlistError, SdcError, OSError) as e:
        print(f"clockcross: {e}", file=sys.stderr)
        return 2

    if args.format == "json":
        text = json_report(res, fail_on)
    elif args.format == "sarif":
        text = sarif_report(res)
    else:
        color = (not args.no_color and not args.output and sys.stdout.isatty()
                 and not os.environ.get("NO_COLOR"))
        text = text_report(res, color=color, fail_on=fail_on, show_waived=args.show_waived,
                           all_crossings=args.crossings)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        try:
            sys.stdout.write(text)
        except UnicodeEncodeError:
            sys.stdout.buffer.write(text.encode("utf-8", "replace"))
    return 1 if failed(res.findings, fail_on) else 0


if __name__ == "__main__":
    sys.exit(main())
