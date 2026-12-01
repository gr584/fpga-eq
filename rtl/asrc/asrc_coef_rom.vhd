-- Interpolator coefficient ROM: ASRC_ROM (asrc_coef_pkg) as a 2560 x 18 dual-port ROM
-- with two registered read ports (read latency 1 clock).
--
-- Coding style matters for Quartus Lite (checked with quartus_map, 10M08): the table
-- is copied into a SIGNAL array of std_logic_vector initialized by a function, and
-- both ports are addressed by `natural range 0 to ASRC_ROM_DEPTH - 1`. That infers one
-- true-dual-port M9K ROM (5 blocks). Indexing the constant directly ends up in logic.
-- Initialized block RAM on the 10M08 needs the device option
--   set_global_assignment -name INTERNAL_FLASH_UPDATE_MODE "SINGLE IMAGE WITH ERAM"
-- (without it quartus_map fails with error 276003).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.asrc_coef_pkg.all;

entity asrc_coef_rom is
  port (
    clk    : in  std_logic;
    addr_a : in  natural range 0 to ASRC_ROM_DEPTH - 1;
    addr_b : in  natural range 0 to ASRC_ROM_DEPTH - 1;
    q_a    : out std_logic_vector(ASRC_ROM_W - 1 downto 0);
    q_b    : out std_logic_vector(ASRC_ROM_W - 1 downto 0)
  );
end entity;

architecture rtl of asrc_coef_rom is
  type rom_t is array (0 to ASRC_ROM_DEPTH - 1) of std_logic_vector(ASRC_ROM_W - 1 downto 0);

  function init_rom return rom_t is
    variable r : rom_t;
  begin
    for i in r'range loop
      r(i) := std_logic_vector(to_signed(ASRC_ROM(i), ASRC_ROM_W));
    end loop;
    return r;
  end function;

  signal rom : rom_t := init_rom;

  -- Slice the ROM 512 deep (5 x M9K in 512 x 18 mode). Without this the fitter picks
  -- deeper, narrower slices and uses 9 M9K for the same 2560 x 18 bits.
  attribute max_depth : integer;
  attribute max_depth of rom : signal is 512;
begin
  process (clk)
  begin
    if rising_edge(clk) then
      q_a <= rom(addr_a);
      q_b <= rom(addr_b);
    end if;
  end process;
end architecture;
