// Small designs, one per behaviour the checker must get right.
// Each module is a separate top; tests/test_rules.py lists what is expected.

module sync2 #(parameter int W = 1) (
  input  logic         clk,
  input  logic [W-1:0] d,
  output logic [W-1:0] q
);
  logic [W-1:0] meta;
  always_ff @(posedge clk) begin
    meta <= d;
    q    <= meta;
  end
endmodule

// ---------------------------------------------------------------- clean

module ok_sync2 (input logic clk_a, clk_b, d, output logic q);
  logic a_q, b_q;
  always_ff @(posedge clk_a) a_q <= d;
  sync2 u_sync (.clk(clk_b), .d(a_q), .q(b_q));
  always_ff @(posedge clk_b) q <= b_q;
endmodule

module ok_sync3 (input logic clk_a, clk_b, d, output logic q);
  logic a_q, s1, s2, s3;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    s1 <= a_q;
    s2 <= s1;
    s3 <= s2;
  end
  assign q = s3 & s2;   // second stage may fan out, first may not
endmodule

// Synchronizer with reset and with an inverter in front: still direct.
module ok_sync_reset (input logic clk_a, clk_b, rst_b_n, d, output logic q);
  logic a_q, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b or negedge rst_b_n)
    if (!rst_b_n) begin
      s1 <= 1'b0;
      s2 <= 1'b0;
    end else begin
      s1 <= ~a_q;
      s2 <= s1;
    end
  assign q = s2;
endmodule

// Logic in front of the synchronizer that only involves the receiving
// domain cannot glitch on the crossing signal.
module ok_gated_by_dst (input logic clk_a, clk_b, d, en_in, output logic q);
  logic a_q, en_b, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    en_b <= en_in;
    s1   <= a_q & en_b;
    s2   <= s1;
  end
  assign q = s2;
endmodule

// Toggle-based pulse synchronizer.
module ok_pulse_sync (input logic clk_a, clk_b, pulse_a, output logic pulse_b);
  logic tgl_a, s1, s2, s3;
  always_ff @(posedge clk_a) if (pulse_a) tgl_a <= ~tgl_a;
  always_ff @(posedge clk_b) begin
    s1 <= tgl_a;
    s2 <= s1;
    s3 <= s2;
  end
  assign pulse_b = s2 ^ s3;
endmodule

// Divided clock: same domain as its parent, so no crossing at all.
module ok_divided_clock (input logic clk, d, output logic q);
  logic div2, a_q;
  always_ff @(posedge clk) div2 <= ~div2;
  always_ff @(posedge clk) a_q <= d;
  always_ff @(posedge div2) q <= a_q;
endmodule

// Request/acknowledge handshake carrying a data word.
module ok_handshake (
  input  logic       clk_a, clk_b, send,
  input  logic [7:0] din,
  output logic [7:0] dout,
  output logic       busy
);
  logic [7:0] data_a;
  logic       req_a, ack_s1, ack_a;
  logic       req_s1, req_b, req_b_d, ack_b;
  always_ff @(posedge clk_a) begin
    ack_s1 <= ack_b;
    ack_a  <= ack_s1;
    if (send && !req_a && !ack_a) begin
      data_a <= din;
      req_a  <= 1'b1;
    end else if (ack_a) begin
      req_a <= 1'b0;
    end
  end
  assign busy = req_a | ack_a;
  always_ff @(posedge clk_b) begin
    req_s1  <= req_a;
    req_b   <= req_s1;
    req_b_d <= req_b;
    if (req_b && !req_b_d) dout <= data_a;
    ack_b <= req_b;
  end
endmodule

// Multi-bit status vector whose bits are never combined again.
module ok_independent_bits (input logic clk_a, clk_b, input logic [3:0] d, output logic [3:0] q);
  logic [3:0] a_q;
  always_ff @(posedge clk_a) a_q <= d;
  sync2 #(.W(4)) u_sync (.clk(clk_b), .d(a_q), .q(q));
endmodule

// Gray-coded counter crossing, bits compared on the other side.
module ok_gray_bus (input logic clk_a, clk_b, inc, output logic match);
  logic [3:0] bin_a, gray_a, gray_b;
  logic [3:0] bin_next;
  assign bin_next = bin_a + {3'b0, inc};
  always_ff @(posedge clk_a) begin
    bin_a  <= bin_next;
    gray_a <= bin_next ^ (bin_next >> 1);
  end
  sync2 #(.W(4)) u_sync (.clk(clk_b), .d(gray_a), .q(gray_b));
  always_ff @(posedge clk_b) match <= (gray_b == 4'b1010);
endmodule

// --------------------------------------------------------------- broken

module bad_unsync (input logic clk_a, clk_b, d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) q <= a_q;
endmodule

// One flop, then logic: the metastable value is used directly.
module bad_one_stage (input logic clk_a, clk_b, d, x, output logic q, r);
  logic a_q, s1;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    s1 <= a_q;
    q  <= s1 & x;
    r  <= s1 | x;
  end
endmodule

// First stage also feeds logic besides the second stage.
module bad_tapped_sync (input logic clk_a, clk_b, d, output logic q, early);
  logic a_q, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    s1 <= a_q;
    s2 <= s1;
    early <= s1 ^ s2;
  end
  assign q = s2;
endmodule

module bad_glitch (input logic clk_a, clk_b, d0, d1, output logic q);
  logic a0, a1;
  always_ff @(posedge clk_a) begin
    a0 <= d0;
    a1 <= d1;
  end
  sync2 u_sync (.clk(clk_b), .d(a0 & a1), .q(q));
endmodule

// Same source reaches the synchronizer over two paths.
module bad_glitch_reconvergent (input logic clk_a, clk_b, d, sel, output logic q);
  logic a_q, sel_b;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) sel_b <= sel;
  sync2 u_sync (.clk(clk_b), .d((a_q & sel_b) | (~a_q & ~sel_b)), .q(q));
endmodule

module bad_bus (input logic clk_a, clk_b, inc, output logic match);
  logic [3:0] cnt_a, cnt_b;
  always_ff @(posedge clk_a) cnt_a <= cnt_a + {3'b0, inc};
  sync2 #(.W(4)) u_sync (.clk(clk_b), .d(cnt_a), .q(cnt_b));
  always_ff @(posedge clk_b) match <= (cnt_b == 4'd9);
endmodule

module bad_reconvergence (input logic clk_a, clk_b, d0, d1, output logic q);
  logic a0, a1, b0, b1;
  always_ff @(posedge clk_a) begin
    a0 <= d0;
    a1 <= d1;
  end
  sync2 u_s0 (.clk(clk_b), .d(a0), .q(b0));
  sync2 u_s1 (.clk(clk_b), .d(a1), .q(b1));
  always_ff @(posedge clk_b) q <= b0 & b1;
endmodule

module bad_fanout (input logic clk_a, clk_b, d, output logic q0, q1);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  sync2 u_s0 (.clk(clk_b), .d(a_q), .q(q0));
  sync2 u_s1 (.clk(clk_b), .d(a_q), .q(q1));
endmodule

// Data captured with an enable that comes from the wrong place.
module bad_unqualified_data (
  input  logic       clk_a, clk_b, load,
  input  logic [7:0] din,
  output logic [7:0] dout
);
  logic [7:0] data_a;
  logic       load_b;
  always_ff @(posedge clk_a) data_a <= din;
  always_ff @(posedge clk_b) begin
    load_b <= load;
    if (load_b) dout <= data_a;
  end
endmodule

// Memory written in one domain with an address from the other.
module bad_mem_write (
  input  logic       clk_a, clk_b, we,
  input  logic [1:0] ra,
  input  logic [7:0] din,
  output logic [7:0] dout
);
  logic [7:0] mem [0:3];
  logic [1:0] wptr_a;
  always_ff @(posedge clk_a) wptr_a <= wptr_a + 2'd1;
  always_ff @(posedge clk_b) if (we) mem[wptr_a] <= din;
  always_ff @(posedge clk_b) dout <= mem[ra];
endmodule

// Three domains: one good crossing, one bad one.
module mixed_three_domains (input logic clk_a, clk_b, clk_c, d, output logic qb, qc);
  logic a_q, b_s1, b_s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    b_s1 <= a_q;
    b_s2 <= b_s1;
  end
  assign qb = b_s2;
  always_ff @(posedge clk_c) qc <= b_s2;
endmodule

// An input port with no declared clock, sampled in two domains.
module port_two_domains (input logic clk_a, clk_b, d, output logic qa, qb);
  always_ff @(posedge clk_a) qa <= d;
  always_ff @(posedge clk_b) qb <= d;
endmodule

// An asynchronous pin taken into two domains, each through its own synchronizer.
module ok_port_synchronized_twice (input logic clk_a, clk_b, pin, output logic qa, qb);
  logic a1, b1;
  always_ff @(posedge clk_a) {qa, a1} <= {a1, pin};
  always_ff @(posedge clk_b) {qb, b1} <= {b1, pin};
endmodule

// A control word held in the source domain and gated by a synchronized
// request with an AND, as register-interface crossings do.
module ok_and_qualifier (input logic clk_a, clk_b, rst_n, go, input logic [1:0] op,
                         input logic [3:0] wd, output logic [3:0] q);
  logic req_a, r1, r2, r3;
  logic [1:0] op_a;
  logic [3:0] wd_a;
  always_ff @(posedge clk_a or negedge rst_n)
    if (!rst_n) begin req_a <= 1'b0; op_a <= '0; wd_a <= '0; end
    else if (go) begin req_a <= ~req_a; op_a <= op; wd_a <= wd; end
  always_ff @(posedge clk_b or negedge rst_n)
    if (!rst_n) {r3, r2, r1} <= 3'b000; else {r3, r2, r1} <= {r2, r1, req_a};
  wire pulse = r2 ^ r3;
  wire [1:0] op_b = op_a & {2{pulse}};
  always_ff @(posedge clk_b or negedge rst_n)
    if (!rst_n) q <= '0;
    else if (op_b[0]) q <= wd_a;
    else if (op_b[1]) q <= '0;
endmodule

// The same gate, but the other input is not a synchronized control.
module bad_and_without_qualifier (input logic clk_a, clk_b, rst_n, go, en_b,
                                  input logic [1:0] op, output logic [1:0] q);
  logic [1:0] op_a;
  logic en_q;
  always_ff @(posedge clk_a or negedge rst_n)
    if (!rst_n) op_a <= '0; else if (go) op_a <= op;
  always_ff @(posedge clk_b or negedge rst_n)
    if (!rst_n) en_q <= 1'b0; else en_q <= en_b;
  wire [1:0] op_b = op_a & {2{en_q}};
  always_ff @(posedge clk_b or negedge rst_n)
    if (!rst_n) q <= '0; else if (op_b[0]) q <= op_b;
endmodule

// A raw signal gated by state that merely descends from a synchronizer: the
// state says nothing about when 'busy_a' is stable.
module bad_and_late_qualifier (input logic clk_a, clk_b, rst_n, go, d,
                               output logic q);
  logic start_a, busy_a, s1, s2, run_b;
  logic [1:0] cnt_b;
  always_ff @(posedge clk_a or negedge rst_n)
    if (!rst_n) begin start_a <= 1'b0; busy_a <= 1'b0; end
    else begin start_a <= go; busy_a <= d; end
  always_ff @(posedge clk_b or negedge rst_n)
    if (!rst_n) {s2, s1} <= 2'b00; else {s2, s1} <= {s1, start_a};
  always_ff @(posedge clk_b or negedge rst_n)
    if (!rst_n) begin run_b <= 1'b0; cnt_b <= '0; end
    else begin
      cnt_b <= cnt_b + 2'd1;
      if (s2) run_b <= 1'b1; else if (cnt_b == 2'd3) run_b <= 1'b0;
    end
  wire take = busy_a & run_b;
  always_ff @(posedge clk_b or negedge rst_n)
    if (!rst_n) q <= 1'b0; else q <= take;
endmodule
