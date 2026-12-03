"""clockcross plugin: clock- and reset-domain crossing checks for Verilog/SystemVerilog.

Registers two read-only tools (``cdc_check``, ``cdc_crossings``). The analysis is
the clockcross package's; Yosys reads the design in a temporary directory that is
removed afterwards. No network, no credentials, no background work, no self-update.
"""

from __future__ import annotations

from . import clockcross_tools as _cc


def register(ctx) -> None:
    """Called once by the plugin loader; register the two read-only CDC/RDC tools."""
    ctx.register_tool(name="cdc_check", toolset="clockcross", schema=_cc.CDC_CHECK, handler=_cc.cdc_check)
    ctx.register_tool(name="cdc_crossings", toolset="clockcross", schema=_cc.CDC_CROSSINGS,
                      handler=_cc.cdc_crossings)
