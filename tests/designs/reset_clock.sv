// Reset and clock-tree cases.

// Reset synchronizer: asynchronous assert, synchronous release.
module ok_reset_sync (input logic clk, arst_n, d, output logic q);
  logic r1, rst_n;
  always_ff @(posedge clk or negedge arst_n)
    if (!arst_n) {rst_n, r1} <= 2'b00;
    else         {rst_n, r1} <= {r1, 1'b1};
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) q <= 1'b0;
    else        q <= d;
endmodule

// A reset made in domain A used as an asynchronous reset in domain B.
module bad_reset_cross (input logic clk_a, clk_b, clear, d, output logic q);
  logic rst_a;
  always_ff @(posedge clk_a) rst_a <= clear;
  always_ff @(posedge clk_b or posedge rst_a)
    if (rst_a) q <= 1'b0;
    else       q <= d;
endmodule

// The same, repaired with a reset synchronizer in domain B.
module ok_reset_cross_synced (input logic clk_a, clk_b, clear, d, output logic q);
  logic rst_a, r1, rst_b;
  always_ff @(posedge clk_a) rst_a <= clear;
  always_ff @(posedge clk_b or posedge rst_a)
    if (rst_a) {rst_b, r1} <= 2'b11;
    else       {rst_b, r1} <= {r1, 1'b0};
  always_ff @(posedge clk_b or posedge rst_b)
    if (rst_b) q <= 1'b0;
    else       q <= d;
endmodule

module bad_reset_glitch (input logic clk, rst_n, d, soft_a, soft_b, output logic q);
  logic sa, sb;
  always_ff @(posedge clk) begin
    sa <= soft_a;
    sb <= soft_b;
  end
  wire rst_comb_n = rst_n & ~(sa ^ sb);
  always_ff @(posedge clk or negedge rst_comb_n)
    if (!rst_comb_n) q <= 1'b0;
    else             q <= d;
endmodule

// Clock gated with a plain AND gate.
module bad_clock_gate (input logic clk, en, d, output logic q);
  logic en_q;
  always_ff @(posedge clk) en_q <= en;
  wire gclk = clk & en_q;
  always_ff @(posedge gclk) q <= d;
endmodule

// Latch-based clock gate: the enable can only change while the clock is low.
module ok_clock_gate_latch (input logic clk, en, d, output logic q);
  logic en_lat;
  always_latch if (!clk) en_lat = en;
  wire gclk = clk & en_lat;
  always_ff @(posedge gclk) q <= d;
endmodule

module clock_mux (input logic clk_a, clk_b, sel, d, output logic q);
  wire clk_m = sel ? clk_b : clk_a;
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_m) q <= a_q;
endmodule

// Clock decoded from counter bits.
module bad_decoded_clock (input logic clk, d, output logic q);
  logic [1:0] cnt;
  always_ff @(posedge clk) cnt <= cnt + 2'd1;
  wire tick = (cnt == 2'd3);
  always_ff @(posedge tick) q <= d;
endmodule

// Clock that comes out of a module the tool cannot see into.
module pll_blackbox_user (input logic ref_clk, d, output logic q);
  logic clk_fast, a_q;
  some_pll u_pll (.ref_i(ref_clk), .clk_o(clk_fast));
  always_ff @(posedge ref_clk) a_q <= d;
  always_ff @(posedge clk_fast) q <= a_q;
endmodule
