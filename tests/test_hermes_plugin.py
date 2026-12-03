"""The Hermes plugin wrapper in hermes/: argument checks, read rules, paging and caching."""
import importlib.util
import json
import os
import sys
import types

import pytest

from conftest import DESIGNS, netlist_path

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "clockcross_hermes_tools", os.path.join(HERE, "..", "hermes", "clockcross_tools.py"))
tools = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tools)

CDC = os.path.join(DESIGNS, "cdc.sv")


def call(fn, **args):
    return json.loads(fn(args))


@pytest.fixture(autouse=True)
def fresh_cache():
    tools._cache.clear()
    yield
    tools._cache.clear()


def test_check_reports_a_failing_design_with_rule_text():
    out = call(tools.cdc_check, files=[CDC], top="bad_bus")
    assert out["ok"] and out["passed"] is False and out["top"] == "bad_bus"
    rules = {f["rule"] for f in out["findings"]["items"]}
    assert "CDC-BUS" in rules and "CDC-BUS" in out["rules"]
    assert out["summary"]["error"] >= 1 and out["by_rule"]["CDC-BUS"] >= 1


def test_paging_and_filters():
    nl = netlist_path(["cdc.sv"], "bad_unsync")
    full = call(tools.cdc_check, files=[nl])
    total = full["findings"]["total"]
    first = call(tools.cdc_check, files=[nl], limit=1)
    assert first["findings"]["returned"] == 1
    assert first["findings"]["next_offset"] == (1 if total > 1 else None)
    errors = call(tools.cdc_check, files=[nl], min_severity="error")
    assert all(i["severity"] == "error" for i in errors["findings"]["items"])
    only = call(tools.cdc_check, files=[nl], rules=["CDC-UNSYNC"])
    assert {i["rule"] for i in only["findings"]["items"]} == {"CDC-UNSYNC"}


def test_crossings_lists_safe_and_unsafe_crossings():
    nl = netlist_path(["cdc.sv"], "ok_sync2")
    out = call(tools.cdc_crossings, files=[nl])
    assert out["ok"] and out["crossings"]["total"] >= 1
    assert all(r["kind"] in ("clock", "reset") for r in out["crossings"]["items"])
    sync = call(tools.cdc_crossings, files=[nl], status="synchronized", kind="clock")
    assert all(r["status"] == "synchronized" and r["kind"] == "clock" for r in sync["crossings"]["items"])


def test_project_file_waivers_and_include_waived(tmp_path):
    nl = netlist_path(["cdc.sv"], "bad_unsync")
    cfg = tmp_path / "clockcross.toml"
    cfg.write_text(f'files = ["{nl.replace(os.sep, "/")}"]\n'
                   '[[waive]]\nrule = "CDC-UNSYNC"\nreason = "reviewed"\n')
    out = call(tools.cdc_check, config=str(cfg))
    assert not any(i["rule"] == "CDC-UNSYNC" for i in out["findings"]["items"])
    shown = call(tools.cdc_check, config=str(cfg), include_waived=True)
    assert any(i.get("waived") for i in shown["findings"]["items"])


@pytest.mark.parametrize("args, message", [
    ({}, "Give 'files'"),
    ({"files": ["no_such_file.sv"], "top": "x"}, "not found"),
    ({"files": [CDC], "top": "bad_bus; tee -q -o x.txt log y"}, "plain identifier"),
    ({"files": [CDC], "top": "bad_bus", "frontend": "vhdl"}, "frontend"),
    ({"files": [CDC], "top": "bad_bus", "defines": {"W": True}}, "string or an integer"),
    ({"files": [DESIGNS], "top": "x"}, "not a regular file"),
    ({"files": [CDC], "top": "bad_bus", "include_dirs": [CDC]}, "not a directory"),
    ({"files": [CDC], "top": "bad_bus", "limit": 0}, "at least 1"),
])
def test_bad_arguments_return_errors_not_exceptions(tmp_path, monkeypatch, args, message):
    monkeypatch.chdir(tmp_path)
    out = call(tools.cdc_check, **args)
    assert out["ok"] is False and message in out["error"]
    assert not (tmp_path / "x.txt").exists()


def _fake_denylist(monkeypatch, check):
    agent = types.ModuleType("agent")
    fs = types.ModuleType("agent.file_safety")
    fs.get_read_block_error = check
    monkeypatch.setitem(sys.modules, "agent", agent)
    monkeypatch.setitem(sys.modules, "agent.file_safety", fs)


def test_hermes_read_denylist_is_honoured(monkeypatch):
    _fake_denylist(monkeypatch, lambda p: "denied by test" if p.endswith("cdc.sv") else None)
    out = call(tools.cdc_check, files=[CDC], top="bad_bus")
    assert out["ok"] is False and "denied by test" in out["error"]


def test_a_failing_denylist_check_refuses_the_read(monkeypatch):
    def broken(path):
        raise RuntimeError("boom")
    _fake_denylist(monkeypatch, broken)
    out = call(tools.cdc_check, files=[CDC], top="bad_bus")
    assert out["ok"] is False and "denylist check failed" in out["error"]


def test_repeated_requests_reuse_one_analysis(monkeypatch):
    import clockcross.api as api
    calls = []
    real = api.check

    def counting(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(api, "check", counting)
    nl = netlist_path(["cdc.sv"], "bad_unsync")
    call(tools.cdc_check, files=[nl])
    call(tools.cdc_check, files=[nl], offset=1)
    call(tools.cdc_crossings, files=[nl])
    assert len(calls) == 1


# --- the review's findings, as regressions ---------------------------------------
def _project(tmp_path, body, include="body.vh"):
    """A two-clock design whose crossing logic lives in an included file."""
    inc = tmp_path / "inc"
    inc.mkdir(exist_ok=True)
    (inc / include).write_text(body)
    top = tmp_path / "top.sv"
    top.write_text(
        "module top(input logic clk_a, input logic clk_b, input logic [3:0] d, output logic [3:0] y);\n"
        "  logic [3:0] r, s1, s2;\n"
        "  always_ff @(posedge clk_a) r <= d;\n"
        f'  `include "{include}"\n'
        "  assign y = s2;\n"
        "endmodule\n")
    return str(top), str(inc)


SAFE = "always_ff @(posedge clk_b) begin s1 <= 4'd0; s2 <= s1; end\n"
UNSAFE = "always_ff @(posedge clk_b) begin s1 <= 4'd0; s2 <= r; end\n"


def test_an_included_file_is_checked_against_the_denylist(tmp_path, monkeypatch):
    top, inc = _project(tmp_path, SAFE, include="secret.vh")
    _fake_denylist(monkeypatch, lambda p: "denied by test" if "secret" in p else None)
    out = call(tools.cdc_check, files=[top], top="top", include_dirs=[inc])
    assert out["ok"] is False and "denied by test" in out["error"]


def test_a_relative_include_outside_the_project_is_checked_too(tmp_path, monkeypatch):
    (tmp_path / "secret").mkdir()
    (tmp_path / "secret" / "env.vh").write_text("SECRETVALUE123\n")
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "t.sv").write_text('module t; wire w; assign w =\n`include "../secret/env.vh"\n;\nendmodule\n')
    _fake_denylist(monkeypatch, lambda p: "denied by test" if "secret" in p.replace("\\", "/") else None)
    out = call(tools.cdc_check, files=[str(proj / "t.sv")], top="t")
    assert out["ok"] is False and "denied by test" in out["error"]
    assert "SECRETVALUE123" not in json.dumps(out)


def test_yosys_messages_are_kept_only_when_they_point_at_admitted_files(tmp_path):
    src = str(tmp_path / "t.sv")
    lines = [
        f"{src}:3: ERROR: syntax error, unexpected ';'",
        f"{tmp_path / 'other.vh'}:1: ERROR: use of undeclared identifier 'SECRETVALUE123'",
        "ERROR: use of undeclared identifier 'SECRETVALUE123'",
        "ERROR: Module `\\sub' referenced in module `\\t' in cell `u_sub' is not part of the design.",
        "ERROR: Can't open include file `defs.vh'!",
        "hint: add the source file that defines the missing module",
    ]
    kept = tools._redact("\n".join(lines), [src])
    assert "SECRETVALUE123" not in kept
    assert kept.splitlines() == [lines[0]] + lines[3:]


def test_a_changed_include_is_not_served_from_the_cache(tmp_path):
    top, inc = _project(tmp_path, SAFE)
    first = call(tools.cdc_check, files=[top], top="top", include_dirs=[inc], frontend="verilog")
    assert first["ok"] and first["summary"]["error"] == 0
    body = os.path.join(inc, "body.vh")
    with open(body, "w") as fh:
        fh.write(UNSAFE)
    st = os.stat(body)
    os.utime(body, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
    second = call(tools.cdc_check, files=[top], top="top", include_dirs=[inc], frontend="verilog")
    assert second["ok"] and second["summary"]["error"] >= 1


def test_link_stubs_are_not_followed(tmp_path, monkeypatch):
    secret = tmp_path / "secret.v"
    secret.write_text("module secret_mod; endmodule\n")
    stub = tmp_path / "stub.v"
    stub.write_text(str(secret))
    _fake_denylist(monkeypatch, lambda p: "denied by test" if p.endswith("secret.v") else None)
    out = call(tools.cdc_check, files=[str(stub)], top="secret_mod")
    assert out["ok"] is False and "denied" not in out["error"]   # read as source, never followed


def test_globs_are_bounded(tmp_path, monkeypatch):
    for i in range(30):
        (tmp_path / f"d{i}").mkdir()
    monkeypatch.setattr(tools, "GLOB_ENTRIES", 10)
    out = call(tools.cdc_check, files=[str(tmp_path / "**" / "*.v")], top="x")
    assert out["ok"] is False and "too much" in out["error"]


def test_globs_expand_like_the_command_line(tmp_path):
    (tmp_path / "a").mkdir()
    for name in ("a/one.sv", "a/two.sv", "a/skip.txt"):
        (tmp_path / name).write_text("")
    assert tools._expand([str(tmp_path / "**" / "*.sv")]) == sorted(
        [str(tmp_path / "a" / "one.sv"), str(tmp_path / "a" / "two.sv")])


def test_the_run_is_isolated_and_bounded(monkeypatch):
    import clockcross.api as api
    seen = {}
    real = api.check

    def spy(*a, **k):
        seen.update(k)
        return real(*a, **k)
    monkeypatch.setattr(api, "check", spy)
    call(tools.cdc_check, files=[CDC], top="bad_bus")
    assert seen["isolated"] is True and seen["resolve_links"] is False
    assert seen["timeout"] == tools.YOSYS_SECONDS


@pytest.mark.parametrize("args, message", [
    ({"include_waived": "false"}, "true or false"),
    ({"rules": ["CDC-UNSYNK"]}, "unknown rule"),
    ({"min_severity": "fatal"}, "min_severity"),
])
def test_options_are_checked_before_the_design_is_read(monkeypatch, args, message):
    import clockcross.api as api
    monkeypatch.setattr(api, "check", lambda *a, **k: pytest.fail("analysis ran"))
    out = call(tools.cdc_check, files=[CDC], top="bad_bus", **args)
    assert out["ok"] is False and message in out["error"]


def test_crossing_options_are_checked():
    out = call(tools.cdc_crossings, files=[CDC], top="bad_bus", status="unsafe")
    assert out["ok"] is False and "status" in out["error"]


# --- second review: reads the pre-scan cannot see stay outside the sandbox ------
TOKEN = "ghp_SECRETTOKEN123"


def _secret_dir(tmp_path):
    sec = tmp_path / "sec"
    sec.mkdir()
    (sec / ".env").write_text(TOKEN + "\n")
    (sec / "data.hex").write_text("deadbeef\n12345678\n")
    return sec


@pytest.mark.parametrize("source", [
    # A1: include name built by macro stringification
    "`define INC(f) `include `\"f`\"\n"
    "module leak(input logic clk, output logic q);\n  `INC(sec/.env) u_x(.clk(clk));\n"
    "  assign q = clk;\nendmodule\n",
    # A2: a "/*" inside a string hides the include from a comment-stripping scan
    'module leak(input logic clk, output logic q);\n  localparam string S = "/*";\n'
    '`include "sec/.env"\n  // */\n  assign q = clk;\nendmodule\n',
    # A3: a memory file named by a constant expression
    'module leak(input logic clk, output logic [31:0] q);\n  logic [31:0] m [0:1];\n'
    '  initial $readmemh({"se", "c/data.hex"}, m);\n  assign q = m[0];\nendmodule\n',
])
@pytest.mark.parametrize("frontend", ["slang", "verilog"])
def test_files_reached_around_the_scan_are_not_visible_to_yosys(tmp_path, source, frontend):
    _secret_dir(tmp_path)
    src = tmp_path / "leak.sv"
    src.write_text(source)
    out = call(tools.cdc_check, files=[str(src)], top="leak", frontend=frontend)
    rows = call(tools.cdc_crossings, files=[str(src)], top="leak", frontend=frontend)
    text = json.dumps(out) + json.dumps(rows)
    assert TOKEN not in text and "deadbeef" not in text.lower()


def test_locations_name_the_original_files(tmp_path):
    out = call(tools.cdc_check, files=[CDC], top="bad_bus")
    locs = [i["to_location"] for i in out["findings"]["items"] if i.get("to_location")]
    assert locs and all("work/fs/" not in l for l in locs)
    # clockcross shows locations relative to the working directory when it can
    real = os.path.normcase(os.path.abspath(CDC))
    assert any(os.path.normcase(os.path.abspath(l.rsplit(":", 1)[0])) == real for l in locs), locs
