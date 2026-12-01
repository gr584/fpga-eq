-- Single-clock simple dual-port RAM (one write port, one registered read port).
-- Written in the Quartus "simple dual-port, single clock" template so it infers
-- block RAM (M9K). Read latency 1 clock. A read of the address being written in the
-- same clock returns the OLD contents (simulation); the datapath never relies on it.
-- No initial contents (block RAM power-up contents are don't-care).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity asrc_ram is
  generic (
    G_AW : positive := 9;   -- address width
    G_DW : positive := 24   -- data width
  );
  port (
    clk   : in  std_logic;
    we    : in  std_logic;
    waddr : in  unsigned(G_AW - 1 downto 0);
    wdata : in  std_logic_vector(G_DW - 1 downto 0);
    raddr : in  unsigned(G_AW - 1 downto 0);
    rdata : out std_logic_vector(G_DW - 1 downto 0)
  );
end entity;

architecture rtl of asrc_ram is
  type mem_t is array (0 to 2**G_AW - 1) of std_logic_vector(G_DW - 1 downto 0);
  signal mem : mem_t;
  signal wa  : natural range 0 to 2**G_AW - 1;
  signal ra  : natural range 0 to 2**G_AW - 1;
begin
  wa <= to_integer(waddr);
  ra <= to_integer(raddr);

  process (clk)
  begin
    if rising_edge(clk) then
      if we = '1' then
        mem(wa) <= wdata;
      end if;
      rdata <= mem(ra);
    end if;
  end process;
end architecture;
