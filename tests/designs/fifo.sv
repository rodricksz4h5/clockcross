// Asynchronous FIFO with Gray-coded pointers, in the usual textbook style.
module async_fifo #(
  parameter int WIDTH = 8,
  parameter int AW    = 3
) (
  input  logic             wclk, wrst_n, winc,
  input  logic [WIDTH-1:0] wdata,
  output logic             wfull,
  input  logic             rclk, rrst_n, rinc,
  output logic [WIDTH-1:0] rdata,
  output logic             rempty
);
  logic [WIDTH-1:0] mem [0:(1<<AW)-1];
  logic [AW:0] wbin, wgray, wbin_next, wgray_next;
  logic [AW:0] rbin, rgray, rbin_next, rgray_next;
  logic [AW:0] rgray_w1, rgray_w2, wgray_r1, wgray_r2;

  // write side
  assign wbin_next  = wbin + {{AW{1'b0}}, (winc & ~wfull)};
  assign wgray_next = (wbin_next >> 1) ^ wbin_next;
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) begin
      wbin  <= '0;
      wgray <= '0;
    end else begin
      wbin  <= wbin_next;
      wgray <= wgray_next;
    end
  always_ff @(posedge wclk)
    if (winc && !wfull) mem[wbin[AW-1:0]] <= wdata;
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) {rgray_w2, rgray_w1} <= '0;
    else         {rgray_w2, rgray_w1} <= {rgray_w1, rgray};
  always_ff @(posedge wclk or negedge wrst_n)
    if (!wrst_n) wfull <= 1'b0;
    else         wfull <= (wgray_next == {~rgray_w2[AW:AW-1], rgray_w2[AW-2:0]});

  // read side
  assign rbin_next  = rbin + {{AW{1'b0}}, (rinc & ~rempty)};
  assign rgray_next = (rbin_next >> 1) ^ rbin_next;
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) begin
      rbin  <= '0;
      rgray <= '0;
    end else begin
      rbin  <= rbin_next;
      rgray <= rgray_next;
    end
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) {wgray_r2, wgray_r1} <= '0;
    else         {wgray_r2, wgray_r1} <= {wgray_r1, wgray};
  always_ff @(posedge rclk or negedge rrst_n)
    if (!rrst_n) rempty <= 1'b1;
    else         rempty <= (rgray_next == wgray_r2);
  assign rdata = mem[rbin[AW-1:0]];
endmodule

// The same FIFO with a registered read port.
module async_fifo_regout (
  input  logic       wclk, wrst_n, winc,
  input  logic [7:0] wdata,
  output logic       wfull,
  input  logic       rclk, rrst_n, rinc,
  output logic [7:0] rdata_q,
  output logic       rempty
);
  logic [7:0] rdata;
  async_fifo u_fifo (.*);
  always_ff @(posedge rclk) if (rinc && !rempty) rdata_q <= rdata;
endmodule

// Broken FIFO: binary pointers cross the domains instead of Gray ones.
module async_fifo_binary_ptr (
  input  logic       wclk, winc,
  input  logic [7:0] wdata,
  input  logic       rclk, rinc,
  output logic [7:0] rdata,
  output logic       rempty
);
  logic [7:0] mem [0:7];
  logic [3:0] wbin, rbin, wbin_r1, wbin_r2;
  always_ff @(posedge wclk) if (winc) begin
    mem[wbin[2:0]] <= wdata;
    wbin <= wbin + 4'd1;
  end
  always_ff @(posedge rclk) begin
    wbin_r1 <= wbin;
    wbin_r2 <= wbin_r1;
    if (rinc && !rempty) rbin <= rbin + 4'd1;
  end
  assign rempty = (rbin == wbin_r2);
  assign rdata  = mem[rbin[2:0]];
endmodule
