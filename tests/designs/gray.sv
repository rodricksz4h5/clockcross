// Multi-bit crossings: which encodings may go through per-bit synchronizers.
// Every module synchronizes a 3- or 4-bit value bit by bit and then uses the
// bits together, so the value must change one bit at a time to be safe.

module bitsync #(parameter int W = 3) (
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

// Johnson counter: one bit changes per step, but there is no XOR encoder.
module gray_johnson (input logic clk_a, rst_a_n, clk_b, step, output logic hit);
  logic [2:0] j_a, j_b;
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n)  j_a <= 3'b000;
    else if (step) j_a <= {j_a[1:0], ~j_a[2]};
  bitsync u_sync (.clk(clk_b), .d(j_a), .q(j_b));
  always_ff @(posedge clk_b) hit <= (j_b == 3'b011);
endmodule

// Gray encoder written as a lookup table, with enable and asynchronous reset.
module gray_lookup (input logic clk_a, rst_a_n, clk_b, step, output logic hit);
  logic [2:0] bin_a, bin_next, gray_a, gray_b;
  assign bin_next = bin_a + 3'd1;
  function automatic logic [2:0] enc(input logic [2:0] b);
    case (b)
      3'd0: enc = 3'b000;
      3'd1: enc = 3'b001;
      3'd2: enc = 3'b011;
      3'd3: enc = 3'b010;
      3'd4: enc = 3'b110;
      3'd5: enc = 3'b111;
      3'd6: enc = 3'b101;
      default: enc = 3'b100;
    endcase
  endfunction
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n) begin
      bin_a  <= '0;
      gray_a <= '0;
    end else if (step) begin
      bin_a  <= bin_next;
      gray_a <= enc(bin_next);
    end
  bitsync u_sync (.clk(clk_b), .d(gray_a), .q(gray_b));
  always_ff @(posedge clk_b) hit <= (gray_b == 3'b110);
endmodule

// Six-state counter (not a power of two) with a reflected code: counts
// 0,1,2 then sets the top bit and counts back down in the low bits.
module gray_reflected_mod6 (input logic clk_a, rst_a_n, clk_b, step, output logic hit);
  logic [2:0] cnt_a, cnt_next, code_a, code_b;
  always_comb begin
    if (cnt_a[1:0] == 2'd2) cnt_next = {~cnt_a[2], 2'd0};
    else                    cnt_next = cnt_a + 3'd1;
  end
  function automatic logic [2:0] enc(input logic [2:0] c);
    logic [1:0] v;
    v   = c[2] ? (2'd2 - c[1:0]) : c[1:0];
    enc = {c[2], v ^ (v >> 1)};
  endfunction
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n) begin
      cnt_a  <= '0;
      code_a <= '0;
    end else if (step) begin
      cnt_a  <= cnt_next;
      code_a <= enc(cnt_next);
    end
  bitsync u_sync (.clk(clk_b), .d(code_a), .q(code_b));
  always_ff @(posedge clk_b) hit <= (code_b == 3'b101);
endmodule

// Gray pointer with a synchronous reset and no asynchronous one.
module gray_sync_reset (input logic clk_a, srst, clk_b, step, output logic hit);
  logic [3:0] bin_a, bin_next, gray_a, gray_b;
  assign bin_next = bin_a + {3'b0, step};
  always_ff @(posedge clk_a)
    if (srst) begin
      bin_a  <= '0;
      gray_a <= '0;
    end else begin
      bin_a  <= bin_next;
      gray_a <= bin_next ^ (bin_next >> 1);
    end
  bitsync #(.W(4)) u_sync (.clk(clk_b), .d(gray_a), .q(gray_b));
  always_ff @(posedge clk_b) hit <= (gray_b == 4'b1000);
endmodule

// ------------------------------------------------------------------ broken

// One-hot ring: two bits change on every step.
module notgray_onehot (input logic clk_a, rst_a_n, clk_b, step, output logic hit);
  logic [2:0] ring_a, ring_b;
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n)  ring_a <= 3'b001;
    else if (step) ring_a <= {ring_a[1:0], ring_a[2]};
  bitsync u_sync (.clk(clk_b), .d(ring_a), .q(ring_b));
  always_ff @(posedge clk_b) hit <= (ring_b == 3'b010);
endmodule

// Gray counter that can also be loaded with any value.
module notgray_loadable (
  input  logic       clk_a, rst_a_n, clk_b, step, load,
  input  logic [2:0] value,
  output logic       hit
);
  logic [2:0] bin_a, bin_next, gray_a, gray_b;
  assign bin_next = load ? value : bin_a + 3'd1;
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n) begin
      bin_a  <= '0;
      gray_a <= '0;
    end else if (step || load) begin
      bin_a  <= bin_next;
      gray_a <= bin_next ^ (bin_next >> 1);
    end
  bitsync u_sync (.clk(clk_b), .d(gray_a), .q(gray_b));
  always_ff @(posedge clk_b) hit <= (gray_b == 3'b110);
endmodule

// The reflected code above with the wrong wrap point: the wrap is a jump.
module notgray_bad_wrap (input logic clk_a, rst_a_n, clk_b, step, output logic hit);
  logic [2:0] bin_a, bin_next, gray_a, gray_b;
  assign bin_next = (bin_a == 3'd5) ? 3'd0 : bin_a + 3'd1;
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n) begin
      bin_a  <= '0;
      gray_a <= '0;
    end else if (step) begin
      bin_a  <= bin_next;
      gray_a <= bin_next ^ (bin_next >> 1);
    end
  bitsync u_sync (.clk(clk_b), .d(gray_a), .q(gray_b));
  always_ff @(posedge clk_b) hit <= (gray_b == 3'b110);
endmodule

// A Gray pointer whose step condition is too wide to enumerate.  The condition
// does not depend on the pointer, so it is one free input to the proof.
module gray_wide_enable (input logic clk_a, rst_a_n, clk_b, input logic [29:0] req,
                         output logic hit);
  logic [3:0] bin_a, bin_next, gray_a, gray_b;
  logic [29:0] req_q;
  wire step = ^(req_q & {req_q[0], req_q[29:1]});
  assign bin_next = bin_a + 4'd1;
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n) begin bin_a <= '0; gray_a <= '0; req_q <= '0; end
    else begin
      req_q <= req;
      if (step) begin bin_a <= bin_next; gray_a <= bin_next ^ (bin_next >> 1); end
    end
  bitsync #(.W(4)) u_sync (.clk(clk_b), .d(gray_a), .q(gray_b));
  always_ff @(posedge clk_b) hit <= (gray_b == 4'b0110);
endmodule

// The same step condition on a pointer that is not Gray coded.
module notgray_wide_enable (input logic clk_a, rst_a_n, clk_b, input logic [29:0] req,
                            output logic hit);
  logic [3:0] bin_a, ptr_a, ptr_b;
  logic [29:0] req_q;
  wire step = ^(req_q & {req_q[0], req_q[29:1]});
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n) begin bin_a <= '0; ptr_a <= '0; req_q <= '0; end
    else begin
      req_q <= req;
      if (step) begin bin_a <= bin_a + 4'd1; ptr_a <= bin_a + 4'd1; end
    end
  bitsync #(.W(4)) u_sync (.clk(clk_b), .d(ptr_a), .q(ptr_b));
  always_ff @(posedge clk_b) hit <= (ptr_b == 4'b0110);
endmodule
