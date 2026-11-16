// A small design with three clock-domain crossings: one done properly and
// two classic mistakes.  Run:
//
//     clockcross examples/demo.sv --top demo

module demo (
  input  logic       clk_a, rst_a_n,
  input  logic       clk_b,
  input  logic       start,
  input  logic       step,
  output logic       started_b,
  output logic       level_hit,
  output logic       busy_b
);
  // ---------------------------------------------------------------- domain a
  logic       start_a, busy_a;
  logic [3:0] count_a;
  always_ff @(posedge clk_a or negedge rst_a_n)
    if (!rst_a_n) begin
      start_a <= 1'b0;
      busy_a  <= 1'b0;
      count_a <= '0;
    end else begin
      start_a <= start;
      busy_a  <= start | step;
      if (step) count_a <= count_a + 4'd1;
    end

  // ---------------------------------------------------------------- domain b
  // 1. Correct: a single bit through two flops.
  logic start_meta;
  always_ff @(posedge clk_b) begin
    start_meta <= start_a;
    started_b  <= start_meta;
  end

  // 2. Wrong: a binary counter synchronized one bit at a time.  The bits can
  //    arrive in different cycles, so count_b can show a value that count_a
  //    never held (7 -> 8 may be seen as 15 or 0).
  logic [3:0] count_meta, count_b;
  always_ff @(posedge clk_b) begin
    count_meta <= count_a;
    count_b    <= count_meta;
    level_hit  <= (count_b == 4'd8);
  end

  // 3. Wrong: no synchronizer at all.
  always_ff @(posedge clk_b) busy_b <= busy_a & started_b;
endmodule
