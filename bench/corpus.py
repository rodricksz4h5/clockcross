"""Run clockcross on published open-source designs and report what it finds.

    python bench/corpus.py [--fetch] [--mutate] [--only NAME] [--markdown FILE]

The designs are cloned at fixed commits into corpus/work (``--fetch``).  Each
entry names a top module and the outcome that was checked by hand; the run
fails if a design that should be clean gains an error, or if a design with
known problems stops reporting them.  ``--mutate`` also breaks every clean
design in small ways (see mutate.py) and counts how many breaks are caught.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
import time
from typing import Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
WORK = os.path.join(os.path.dirname(HERE), "corpus", "work")

import mutate  # noqa: E402
from clockcross.analysis import Options, analyze  # noqa: E402
from clockcross.frontend import FrontendError, Sources, synthesize  # noqa: E402
from clockcross.netlist import Netlist  # noqa: E402

REPOS = {
    "common_cells": ("https://github.com/pulp-platform/common_cells", "e73baae"),
    "tech_cells_generic": ("https://github.com/pulp-platform/tech_cells_generic", "55cb545"),
    "verilog-axis": ("https://github.com/alexforencich/verilog-axis", "48ff7a7"),
    "verilog-ethernet": ("https://github.com/alexforencich/verilog-ethernet", "77320a9"),
    "wb2axip": ("https://github.com/ZipCPU/wb2axip", "2e8d3bc"),
    "ethmac": ("https://github.com/freecores/ethmac", "dd26899"),
    "opentitan": ("https://github.com/lowRISC/opentitan", "4ced702"),
}

PULP = ["common_cells/src/*.sv", "common_cells/src/deprecated/*.sv", "tech_cells_generic/src/rtl/*.sv",
        "tech_cells_generic/src/deprecated/*.sv"]
PULP_INC = ["common_cells/include"]
OT = ["opentitan/hw/ip/prim/rtl/*.sv", "opentitan/hw/ip/prim_generic/rtl/*.sv"]
# full IP blocks also need the bus, the top-level packages and generated IPs
OT_IP = OT + ["opentitan/hw/ip/tlul/rtl/*.sv", "opentitan/hw/top_earlgrey/rtl/*.sv",
              "opentitan/hw/top_earlgrey/rtl/autogen/*.sv",
              "opentitan/hw/top_earlgrey/ip_autogen/*/rtl/*.sv",
              "opentitan/hw/ip/*/rtl/*_pkg.sv", "opentitan/hw/vendor/lowrisc_ibex/rtl/*_pkg.sv"]
OT_INC = ["opentitan/hw/ip/prim/rtl"]
VE = ["verilog-ethernet/rtl/*.v", "verilog-ethernet/lib/axis/rtl/*.v"]

# expect: "clean" = no errors; a number = at least that many errors (known issues)
DESIGNS: List[dict] = [
    dict(name="axis_async_fifo", repo="verilog-axis", files=["verilog-axis/rtl/*.v"],
         top="axis_async_fifo", expect="clean"),
    dict(name="axis_async_fifo_adapter", repo="verilog-axis", files=["verilog-axis/rtl/*.v"],
         top="axis_async_fifo_adapter", expect="clean"),
    dict(name="eth_mac_1g_fifo", repo="verilog-ethernet", files=VE, top="eth_mac_1g_fifo",
         expect="clean"),
    dict(name="zipcpu afifo", repo="wb2axip", files=["wb2axip/rtl/*.v"], top="afifo",
         expect="clean"),
    dict(name="zipcpu axixclk", repo="wb2axip", files=["wb2axip/rtl/*.v"], top="axixclk",
         expect="clean"),
    dict(name="zipcpu apbxclk", repo="wb2axip", files=["wb2axip/rtl/*.v"], top="apbxclk",
         expect="clean"),
    dict(name="zipcpu wbxclk", repo="wb2axip", files=["wb2axip/rtl/*.v"], top="wbxclk",
         expect="clean"),
    dict(name="pulp cdc_fifo_gray", repo="common_cells", files=PULP, inc=PULP_INC,
         top="cc_cdc_fifo_gray", expect="clean"),
    dict(name="pulp cdc_2phase", repo="common_cells", files=PULP, inc=PULP_INC,
         top="cc_cdc_2phase", expect="clean"),
    dict(name="pulp cdc_4phase", repo="common_cells", files=PULP, inc=PULP_INC,
         top="cc_cdc_4phase", expect="clean"),
    dict(name="pulp cdc_fifo_2phase", repo="common_cells", files=PULP, inc=PULP_INC,
         top="cc_cdc_fifo_2phase", expect="clean"),
    dict(name="opentitan prim_fifo_async", repo="opentitan", files=OT, inc=OT_INC,
         top="prim_fifo_async", expect="clean"),
    dict(name="opentitan prim_fifo_async (depth 16)", repo="opentitan", files=OT, inc=OT_INC,
         top="prim_fifo_async", params={"Depth": "16"}, expect="clean"),
    dict(name="opentitan prim_fifo_async_simple", repo="opentitan", files=OT, inc=OT_INC,
         top="prim_fifo_async_simple", expect="clean"),
    dict(name="opentitan prim_pulse_sync", repo="opentitan", files=OT, inc=OT_INC,
         top="prim_pulse_sync", expect="clean"),
    dict(name="opentitan prim_sync_reqack", repo="opentitan", files=OT, inc=OT_INC,
         top="prim_sync_reqack", expect="clean"),
    dict(name="opentitan prim_sync_reqack_data", repo="opentitan", files=OT, inc=OT_INC,
         top="prim_sync_reqack_data", expect="clean"),
    dict(name="opentitan prim_reg_cdc", repo="opentitan", files=OT, inc=OT_INC,
         top="prim_reg_cdc", expect="clean"),
    dict(name="pulp cdc_2phase_clearable", repo="common_cells", files=PULP, inc=PULP_INC,
         top="cc_cdc_2phase_clearable", expect="clean"),
    dict(name="pulp cdc_fifo_gray_clearable", repo="common_cells", files=PULP, inc=PULP_INC,
         top="cc_cdc_fifo_gray_clearable", expect="clean"),
    dict(name="pulp cdc_reset_ctrlr", repo="common_cells", files=PULP, inc=PULP_INC,
         top="cc_cdc_reset_ctrlr", expect="clean"),
    # reset-domain structures
    dict(name="opentitan rstmgr_leaf_rst", repo="opentitan", files=OT_IP, inc=OT_INC,
         top="rstmgr_leaf_rst", expect="clean", constants={"scanmode_i": 9}),
    dict(name="opentitan rstmgr_cnsty_chk", repo="opentitan", files=OT_IP, inc=OT_INC,
         top="rstmgr_cnsty_chk", expect="clean"),
    dict(name="opentitan prim_subreg_shadow", repo="opentitan", files=OT, inc=OT_INC,
         top="prim_subreg_shadow", expect="clean",
         reset_groups=[["rst_ni", "rst_shadowed_ni"]]),
    # the same block without saying its two resets are copies of one
    dict(name="opentitan prim_subreg_shadow (resets undeclared)", repo="opentitan", files=OT,
         inc=OT_INC, top="prim_subreg_shadow", expect=4, expect_rules=["RDC-CROSS"]),
    # whole IP blocks, with the few declarations a user would write
    dict(name="opentitan uart", repo="opentitan", files=OT_IP + ["opentitan/hw/ip/uart/rtl/*.sv"],
         inc=OT_INC, top="uart", expect="clean", mutate=False),
    dict(name="opentitan i2c", repo="opentitan", files=OT_IP + ["opentitan/hw/ip/i2c/rtl/*.sv"],
         inc=OT_INC, top="i2c", expect="clean", mutate=False),
    dict(name="opentitan sysrst_ctrl", repo="opentitan",
         files=OT_IP + ["opentitan/hw/ip/sysrst_ctrl/rtl/*.sv"], inc=OT_INC, top="sysrst_ctrl",
         expect="clean", mutate=False),
    # two interrupt bits synchronized separately and merged into one enable
    dict(name="opentitan aon_timer", repo="opentitan",
         files=OT_IP + ["opentitan/hw/ip/aon_timer/rtl/*.sv"], inc=OT_INC, top="aon_timer",
         expect=1, expect_rules=["CDC-BUS"], mutate=False),
    # registers kept through a system reset are written from logic that is not
    dict(name="opentitan rstmgr", repo="opentitan", files=OT_IP, inc=OT_INC, top="rstmgr",
         expect=13, expect_rules=["RDC-CROSS"], mutate=False,
         constants={"scanmode_i": 9}, synchronous=[["clk_i", "clk_por_i"]],
         reset_order=[["rst_por_ni", "rst_ni"]]),
    # chip select used as a reset, clocks from pins: the hardest block there is
    dict(name="opentitan spi_device", repo="opentitan",
         files=OT_IP + ["opentitan/hw/ip/spi_device/rtl/*.sv"], inc=OT_INC, top="spi_device",
         expect=12, expect_rules=["CDC-GLITCH", "CDC-UNSYNC", "RDC-CROSS", "RST-CROSS"],
         mutate=False, constants={"scanmode_i": 9},
         static=["u_reg.u_*", "u_spi_tpm.sys_clk_tpm_cfg"],
         quiet_resets=["cio_csb_i", "cio_tpm_csb_i", "u_rst_spi_out_sync.q_o",
                       "u_tpm_rst_out_sync.q_o"]),
    dict(name="opencores ethmac", repo="ethmac", files=["ethmac/rtl/verilog/*.v"],
         inc=["ethmac/rtl/verilog"], top="ethmac", expect=20,
         static=["ethreg1.*"]),
]


def fetch() -> None:
    os.makedirs(WORK, exist_ok=True)
    for name, (url, rev) in REPOS.items():
        dest = os.path.join(WORK, name)
        if os.path.isdir(dest):
            continue
        subprocess.run(["git", "clone", "--filter=blob:none", url, dest], check=True)
        subprocess.run(["git", "-C", dest, "checkout", "-q", rev], check=True)


def run_one(d: dict, do_mutate: bool) -> dict:
    files: List[str] = []
    for pat in d["files"]:
        files += sorted(glob.glob(os.path.join(WORK, pat)))
    row = {"name": d["name"], "top": d["top"], "expect": d["expect"]}
    if not files:
        row["status"] = "missing"
        return row
    keep = os.path.join(WORK, "nl", d["name"].replace(" ", "_").replace("(", "").replace(")", ""))
    src = Sources(files=files, top=d["top"],
                  include_dirs=[os.path.join(WORK, i) for i in d.get("inc", [])],
                  defines=d.get("defines", {}), parameters=d.get("params", {}))
    t0 = time.time()
    try:
        path, _ = synthesize(src, keep_dir=keep)
    except FrontendError as e:
        row["status"] = "read error"
        row["detail"] = (e.log or str(e)).strip().splitlines()[0][:200]
        return row
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    t1 = time.time()
    opts = Options(static=list(d.get("static", [])), constants=dict(d.get("constants", {})),
                   reset_groups=[list(g) for g in d.get("reset_groups", [])],
                   reset_order=[list(g) for g in d.get("reset_order", [])],
                   synchronous=[list(g) for g in d.get("synchronous", [])],
                   quiet_resets=list(d.get("quiet_resets", [])))
    res = analyze(Netlist(data, d["top"]), opts)
    t2 = time.time()
    sev = {"error": 0, "warning": 0, "info": 0}
    for f in res.findings:
        sev[f.severity] += 1
    st: Dict[str, int] = {}
    for c in res.crossings:
        st[c.status] = st.get(c.status, 0) + 1
    rst: Dict[str, int] = {}
    for c in res.reset_crossings:
        rst[c.status] = rst.get(c.status, 0) + 1
    row.update(reset_domains=len(res.reset_domains), reset_crossings=rst)
    row.update(domains=len(res.domains), crossings=len(res.crossings), by_status=st,
               errors=sev["error"], warnings=sev["warning"],
               read_s=round(t1 - t0, 1), check_s=round(t2 - t1, 1),
               rules=sorted({f.rule for f in res.findings if f.severity == "error"}))
    if d["expect"] == "clean":
        row["status"] = "ok" if sev["error"] == 0 else "UNEXPECTED ERRORS"
    else:
        row["status"] = "ok" if sev["error"] >= d["expect"] else "LOST FINDINGS"
        if d.get("expect_rules") and row["rules"] != sorted(d["expect_rules"]):
            row["status"] = "WRONG FINDINGS"
    row["cells"] = res.stats["cells"]
    row["bits"] = res.stats["storage_bits"]
    if do_mutate and d.get("mutate", True) and d["expect"] == "clean" and sev["error"] == 0:
        m = mutate.run(data, d["top"], opts)
        row["mutants"] = mutate.summarize(m)
        row["missed"] = [f"{r['kind']} {r['target']}" for r in m["mutants"] if not r["detected"]]
    return row


def markdown(rows: List[dict]) -> str:
    out = ["| design | flop bits | clock domains | crossings | reset domains | errors | warnings "
           "| read | check |",
           "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if "errors" not in r:
            out.append(f"| {r['name']} | {r['status']} | | | | | | | |")
            continue
        out.append(f"| {r['name']} | {r['bits']} | {r['domains']} | {r['crossings']} | "
                   f"{r['reset_domains']} | "
                   f"{r['errors']} | "
                   f"{r['warnings']} | {r['read_s']} s | {r['check_s']} s |")
    kinds: Dict[str, List[int]] = {}
    for r in rows:
        for k, (hit, total) in r.get("mutants", {}).items():
            e = kinds.setdefault(k, [0, 0])
            e[0] += hit
            e[1] += total
    if kinds:
        out += ["", "| seeded fault | caught |", "|---|---|"]
        for k, (hit, total) in sorted(kinds.items()):
            out.append(f"| {k} | {hit} / {total} |")
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--mutate", action="store_true")
    ap.add_argument("--only")
    ap.add_argument("--markdown")
    args = ap.parse_args(argv)
    if args.fetch:
        fetch()
    rows = []
    bad = 0
    for d in DESIGNS:
        if args.only and args.only not in d["name"]:
            continue
        r = run_one(d, args.mutate)
        rows.append(r)
        line = f"{r['status']:<18} {r['name']:<40}"
        if "errors" in r:
            line += (f" domains={r['domains']} crossings={r['crossings']} {r['by_status']} "
                     f"resets={r['reset_domains']} {r['reset_crossings'] or ''} "
                     f"errors={r['errors']} warnings={r['warnings']} "
                     f"({r['read_s']}+{r['check_s']} s) {' '.join(r['rules'])}")
        else:
            line += " " + r.get("detail", "")
        print(line, flush=True)
        if "mutants" in r:
            print("    seeded faults caught: " +
                  ", ".join(f"{k} {h}/{t}" for k, (h, t) in sorted(r["mutants"].items())),
                  flush=True)
            for m in r["missed"][:8]:
                print("    MISSED " + m, flush=True)
        if r["status"] != "ok" or r.get("missed"):
            bad += 1
    if args.markdown:
        with open(args.markdown, "w", encoding="utf-8") as fh:
            fh.write(markdown(rows))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
