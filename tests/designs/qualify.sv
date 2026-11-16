// What may and may not count as a qualifier for an unsynchronized crossing.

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

// A request pulse qualifies both the payload and the command that selects
// what to do with it.
module ok_handshake_decode (
  input  logic       clk_a, clk_b, send,
  input  logic [1:0] cmd,
  input  logic [7:0] din,
  output logic [7:0] r0, r1
);
  logic [7:0] data_a;
  logic [1:0] cmd_a;
  logic       req_a, req_b, req_b_d;
  always_ff @(posedge clk_a)
    if (send) begin
      data_a <= din;
      cmd_a  <= cmd;
      req_a  <= ~req_a;
    end
  sync2 u_req (.clk(clk_b), .d(req_a), .q(req_b));
  always_ff @(posedge clk_b) begin
    req_b_d <= req_b;
    if (req_b != req_b_d)
      case (cmd_a)
        2'd0:    r0 <= data_a;
        2'd1:    r1 <= data_a;
        default: r0 <= ~data_a;
      endcase
  end
endmodule

// A synchronized Gray pointer says there is data: it qualifies the payload.
module ok_data_under_pointer (
  input  logic       clk_a, rst_a_n, clk_b, push,
  input  logic [7:0] din,
  output logic [7:0] dout
);
  logic [7:0] data_a;
  logic [2:0] bin_a, bin_next, gray_a, gray_b, seen_b;
  assign bin_next = bin_a + 3'd1;
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n) begin
      bin_a  <= '0;
      gray_a <= '0;
    end else if (push) begin
      bin_a  <= bin_next;
      gray_a <= bin_next ^ (bin_next >> 1);
      data_a <= din;
    end
  sync2 #(.W(3)) u_ptr (.clk(clk_b), .d(gray_a), .q(gray_b));
  always_ff @(posedge clk_b) begin
    seen_b <= gray_b;
    if (gray_b != seen_b) dout <= data_a;
  end
endmodule

// ------------------------------------------------------------------ broken

// ...but it does not make an unrelated raw flag safe to branch on.
module bad_control_under_pointer (
  input  logic clk_a, rst_a_n, clk_b, push, flag,
  output logic toggled
);
  logic       flag_a;
  logic [2:0] bin_a, bin_next, gray_a, gray_b, seen_b;
  assign bin_next = bin_a + 3'd1;
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n) begin
      bin_a  <= '0;
      gray_a <= '0;
      flag_a <= 1'b0;
    end else begin
      flag_a <= flag;
      if (push) begin
        bin_a  <= bin_next;
        gray_a <= bin_next ^ (bin_next >> 1);
      end
    end
  sync2 #(.W(3)) u_ptr (.clk(clk_b), .d(gray_a), .q(gray_b));
  always_ff @(posedge clk_b) begin
    seen_b <= gray_b;
    if (gray_b != seen_b) begin
      if (flag_a) toggled <= ~toggled;
    end
  end
endmodule

// One pointer bit skips its synchronizer; its synchronized siblings cannot
// vouch for it.
module bad_sibling_qualifier (
  input  logic clk_a, rst_a_n, clk_b, push,
  output logic q
);
  logic [2:0] bin_a, bin_next, gray_a;
  logic [1:0] hi_b;
  assign bin_next = bin_a + 3'd1;
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n) begin
      bin_a  <= '0;
      gray_a <= '0;
    end else if (push) begin
      bin_a  <= bin_next;
      gray_a <= bin_next ^ (bin_next >> 1);
    end
  sync2 #(.W(2)) u_hi (.clk(clk_b), .d(gray_a[2:1]), .q(hi_b));
  always_ff @(posedge clk_b)
    if (hi_b[1]) q <= gray_a[0];
    else if (hi_b[0]) q <= ~gray_a[0];
endmodule

// A synchronized reset tells the other side about a reset, not about when
// data is stable.
module bad_reset_as_qualifier (
  input  logic       clk_a, arst_n, clk_b,
  input  logic [3:0] din,
  output logic [3:0] dout
);
  logic [3:0] data_a;
  logic       rst_a, rst_b;
  always_ff @(posedge clk_a or negedge arst_n)
    if (!arst_n) rst_a <= 1'b1;
    else         rst_a <= 1'b0;
  always_ff @(posedge clk_a) data_a <= din;
  sync2 u_rst (.clk(clk_b), .d(rst_a), .q(rst_b));
  always_ff @(posedge clk_b)
    if (rst_b) dout <= '0;
    else       dout <= data_a;
endmodule

// A binary count synchronized bit by bit and used only to make a flag that
// gates other logic.  No flop captures the count itself.
module bad_bus_flag_only (
  input  logic clk_a, rst_a_n, clk_b, step, d,
  output logic q
);
  logic [3:0] cnt_a, cnt_b;
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n)  cnt_a <= '0;
    else if (step) cnt_a <= cnt_a + 4'd1;
  sync2 #(.W(4)) u_cnt (.clk(clk_b), .d(cnt_a), .q(cnt_b));
  always_ff @(posedge clk_b)
    if (cnt_b == 4'd9) q <= d;
endmodule
