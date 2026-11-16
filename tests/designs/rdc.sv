// Reset-domain crossing cases.  One clock unless a module says otherwise.

// Two resets, no path between the logic they reset.
module ok_rdc_separate (input logic clk, rst_a_n, rst_b_n, da, db, output logic qa, qb);
  always_ff @(posedge clk or negedge rst_a_n)
    if (!rst_a_n) qa <= 1'b0; else qa <= da;
  always_ff @(posedge clk or negedge rst_b_n)
    if (!rst_b_n) qb <= 1'b0; else qb <= db;
endmodule

// A flop reset by rst_a feeds a flop reset by rst_b, which keeps running.
module bad_rdc_direct (input logic clk, rst_a_n, rst_b_n, d, output logic q);
  logic a_q;
  always_ff @(posedge clk or negedge rst_a_n)
    if (!rst_a_n) a_q <= 1'b0; else a_q <= d;
  always_ff @(posedge clk or negedge rst_b_n)
    if (!rst_b_n) q <= 1'b0; else q <= a_q;
endmodule

// The same path, with a two-flop synchronizer in the running domain.
module ok_rdc_synchronized (input logic clk, rst_a_n, rst_b_n, d, output logic q);
  logic a_q, m1, m2;
  always_ff @(posedge clk or negedge rst_a_n)
    if (!rst_a_n) a_q <= 1'b0; else a_q <= d;
  always_ff @(posedge clk or negedge rst_b_n)
    if (!rst_b_n) {m2, m1} <= 2'b00; else {m2, m1} <= {m1, a_q};
  always_ff @(posedge clk or negedge rst_b_n)
    if (!rst_b_n) q <= 1'b0; else q <= m2 ^ q;
endmodule

// Logic between the two domains in front of the synchronizer: not accepted.
module bad_rdc_sync_with_logic (input logic clk, rst_a_n, rst_b_n, d, e, output logic q);
  logic a_q, b_q, m1;
  always_ff @(posedge clk or negedge rst_a_n)
    if (!rst_a_n) {a_q, b_q} <= 2'b00; else {a_q, b_q} <= {d, e};
  always_ff @(posedge clk or negedge rst_b_n)
    if (!rst_b_n) {q, m1} <= 2'b00; else {q, m1} <= {m1, a_q ^ b_q};
endmodule

// Both resets come from the same pin, one through a reset synchronizer.
module ok_rdc_same_root (input logic clk, rst_n, d, output logic q);
  logic r1, rst_sync_n, a_q;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) {rst_sync_n, r1} <= 2'b00; else {rst_sync_n, r1} <= {r1, 1'b1};
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) a_q <= 1'b0; else a_q <= d;
  always_ff @(posedge clk or negedge rst_sync_n)
    if (!rst_sync_n) q <= 1'b0; else q <= a_q;
endmodule

// Power-on reset plus a soft reset for one block.  Into the block is fine,
// because the power-on reset holds the block too; out of it is a crossing.
module bad_rdc_soft_reset (input logic clk, por_n, soft_req, d, output logic q, busy);
  logic soft_q, core_q;
  always_ff @(posedge clk or negedge por_n)
    if (!por_n) soft_q <= 1'b0; else soft_q <= soft_req;
  wire core_rst_n = por_n & ~soft_q;
  always_ff @(posedge clk or negedge core_rst_n)
    if (!core_rst_n) core_q <= 1'b0; else core_q <= d & busy;
  always_ff @(posedge clk or negedge por_n)
    if (!por_n) busy <= 1'b0; else busy <= core_q;
  assign q = core_q;
endmodule

// Same structure with the outgoing signal taken through a synchronizer.
module ok_rdc_soft_reset (input logic clk, por_n, soft_req, d, output logic q, busy);
  logic soft_q, core_q, m1;
  always_ff @(posedge clk or negedge por_n)
    if (!por_n) soft_q <= 1'b0; else soft_q <= soft_req;
  wire core_rst_n = por_n & ~soft_q;
  always_ff @(posedge clk or negedge core_rst_n)
    if (!core_rst_n) core_q <= 1'b0; else core_q <= d & busy;
  always_ff @(posedge clk or negedge por_n)
    if (!por_n) {busy, m1} <= 2'b00; else {busy, m1} <= {m1, core_q};
  assign q = core_q;
endmodule

// The crossing hides behind a register that has no reset at all.
module bad_rdc_through_unreset (input logic clk, rst_a_n, rst_b_n, d, e, output logic q);
  logic a_q, hold;
  always_ff @(posedge clk or negedge rst_a_n)
    if (!rst_a_n) a_q <= 1'b0; else a_q <= d;
  always_ff @(posedge clk) hold <= a_q & e;
  always_ff @(posedge clk or negedge rst_b_n)
    if (!rst_b_n) q <= 1'b0; else q <= hold | (q & e);
endmodule

// Unreset data registers inside one reset domain: nothing keeps running.
module ok_rdc_unreset_contained (input logic clk, rst_n, input logic [7:0] d,
                                 input logic vld, output logic [7:0] q, output logic q_vld);
  logic [7:0] stage;
  logic vld_q;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) vld_q <= 1'b0; else vld_q <= vld;
  always_ff @(posedge clk) if (vld_q) stage <= d;
  always_ff @(posedge clk) q <= stage;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) q_vld <= 1'b0; else q_vld <= vld_q;
endmodule

// A write enable that can be cut short by a reset the memory's reader ignores.
module bad_rdc_memory (input logic clk, rst_a_n, rst_b_n, we,
                       input logic [1:0] wa, ra, input logic [3:0] wd,
                       output logic [3:0] rd);
  logic we_q;
  logic [3:0] mem [4];
  always_ff @(posedge clk or negedge rst_a_n)
    if (!rst_a_n) we_q <= 1'b0; else we_q <= we;
  always_ff @(posedge clk) if (we_q) mem[wa] <= wd;
  always_ff @(posedge clk or negedge rst_b_n)
    if (!rst_b_n) rd <= '0; else rd <= mem[ra];
endmodule

// A hierarchy of resets, used for the reset_order test.
module rdc_ordered (input logic clk, por_n, sys_rst_n, d, output logic q_por, q_sys);
  logic a_q;
  always_ff @(posedge clk or negedge por_n)
    if (!por_n) a_q <= 1'b0; else a_q <= d;
  always_ff @(posedge clk or negedge sys_rst_n)
    if (!sys_rst_n) q_sys <= 1'b0; else q_sys <= a_q;
  always_ff @(posedge clk or negedge por_n)
    if (!por_n) q_por <= 1'b0; else q_por <= q_sys;
endmodule

// A scan mux on the reset.  With the test select tied off there is one domain.
module rdc_scan_mux (input logic clk, rst_n, scan_rst_n, scan_mode, d, output logic q);
  logic a_q;
  wire rst_mux_n = scan_mode ? scan_rst_n : rst_n;
  always_ff @(posedge clk or negedge rst_mux_n)
    if (!rst_mux_n) a_q <= 1'b0; else a_q <= d;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 1'b0; else q <= a_q;
endmodule

// The same mux built from gates, selected by a decoded multi-bit test code.
module rdc_scan_decode (input logic clk, rst_n, scan_rst_n, input logic [3:0] scan_mode,
                        input logic d, output logic q);
  logic a_q;
  wire sel = (scan_mode == 4'h6);
  wire rst_mux_n = (sel & scan_rst_n) | (~sel & rst_n);
  always_ff @(posedge clk or negedge rst_mux_n)
    if (!rst_mux_n) a_q <= 1'b0; else a_q <= d;
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 1'b0; else q <= a_q;
endmodule

// Different clocks: the clock crossing rules own this path, not the reset ones.
module ok_rdc_other_clock (input logic clk_a, clk_b, rst_a_n, rst_b_n, d, output logic q);
  logic a_q, m1;
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n) a_q <= 1'b0; else a_q <= d;
  always_ff @(posedge clk_b or negedge rst_b_n)
    if (!rst_b_n) {q, m1} <= 2'b00; else {q, m1} <= {m1, a_q};
endmodule
