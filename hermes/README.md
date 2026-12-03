# clockcross for Hermes

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin that checks
Verilog and SystemVerilog designs for unsafe clock-domain and reset-domain
crossings (CDC/RDC), the checks commercial CDC tools sell. The analysis is
[clockcross](../README.md); Yosys reads and elaborates the design, which is never
simulated.

## Tools

| Tool | What it answers |
|---|---|
| `cdc_check` | Pass or fail, counts by severity and rule, the clock domains found, crossing counts by handling, fix hints, and the findings (paged) with the source and destination signals, their domains and source locations. Filters: lowest severity, rules, waived findings. |
| `cdc_crossings` | Every clock and reset crossing, safe ones included: source and destination, domains, width, and whether it is synchronized, Gray-coded, qualified or a violation. Use it to review the synchronizers a design relies on. |

Both take the same design arguments and reuse one analysis, so paging and
switching between them does not read the design again.

Rules: `CDC-UNSYNC`, `CDC-GLITCH`, `CDC-BUS`, `CDC-RECONV`, `CDC-FANOUT`,
`CDC-QUALIFIED`, `CDC-PORT`, `RST-CROSS`, `RST-GLITCH`, `RST-UNSYNC`, `RDC-CROSS`,
`RDC-NORESET`, `CLK-GATE`, `CLK-MUX` (see the clockcross README for each).

Example, OpenTitan `aon_timer`:

```
cdc_check(files=[...rtl/*.sv], top="aon_timer", include_dirs=[...])
passed: false   summary: error 1, info 99
clock domains: clk_aon_i, clk_i   crossings: qualified 97, synchronized 24, violation 1
CDC-BUS  u_aon_intr_flop.q_o -> u_reg.u_intr_state_wdog_timer_bark.q   prim_subreg.sv:58
```

## Input

- `files`: source files (globs such as `rtl/**/*.sv` allowed) or one Yosys JSON
  netlist; `top`: the top module.
- `include_dirs`, `defines`, `parameters`, `sdc`, `frontend` (`slang` for full
  SystemVerilog, `verilog`, or `auto`).
- `config`: a `clockcross.toml` project file for everything else: clocks,
  synchronous clock groups, the clocks of inputs and resets, reset order and
  groups, constants such as a scan-mode select, and waivers, each with a reason.
  With OpenTitan `rstmgr`'s scan mode, clock pair and reset order declared this
  way, `cdc_check` reports its 13 `RDC-CROSS` paths.

## Install

```
hermes plugins install clockcross
```

It depends on the `clockcross` package, which brings `yowasp-yosys` (Yosys built
for WebAssembly: an 18 MB download, 83 MB installed) so no Yosys installation is
needed.

## What it touches

- Reads, read-only, the design files, include directories, project file and SDC
  files you name, every file the sources `` `include `` (followed the way the
  Verilog readers resolve them) and every existing file a string literal in the
  sources names, which covers `$readmemh` memory files. Each of these is checked
  against Hermes' read denylist and a 64 MiB size limit before Yosys starts; an
  `` `include `` whose name comes from a macro is refused.
- Yosys always runs as the `yowasp-yosys` WebAssembly build through the current
  Python interpreter, never a native `yosys`, so that it can be confined: it sees
  only a temporary directory holding copies of the admitted files, and a file the
  sources reach any other way (a computed `$readmemh` path, a macro-built
  include) does not exist for it. The directory is removed afterwards.
- Yosys runs as a subprocess with a minimal environment, no stdin and a
  10-minute budget for one call. Names, values and paths that could add commands
  to the Yosys script or its command file are refused, Git symbolic-link stubs
  are not followed, and Yosys messages are returned only when they point at an
  admitted file.
- The WebAssembly build keeps a compiled cache of about 360 MB in the user cache
  directory (`YoWASP`), created on first use.
- No network, no credentials, no background work, no self-update.

## Limits

- The design is flattened, so it suits IP blocks rather than a whole SoC.
- Qualifier checks are structural; reset scenarios are not simulated.
- A design Yosys cannot elaborate returns Yosys's error lines in `yosys_log`.

## Licence

Apache-2.0, as clockcross.
