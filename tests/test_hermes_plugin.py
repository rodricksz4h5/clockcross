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
