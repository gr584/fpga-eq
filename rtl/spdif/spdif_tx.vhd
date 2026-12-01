-- S/PDIF (IEC 60958 consumer) transmitter: biphase-mark encoder.
--
-- One UI per ui_tick (ui_tick = '1' when clk = 128 * fs).  Frame 0 of each 192-frame
-- block starts with a Z preamble, other frames with X; channel B always Y.
-- V = U = 0, C = cs_bits(frame) for frames 0..39 of the block (0 afterwards), even
-- parity.  cs_bits is sampled once per block, at the start of frame 0.
--
-- sample_req pulses on the clock that latches sample_a/sample_b for the frame whose
-- first UI is being emitted on that same clock; the caller then has a whole frame
-- (128 UI) to present the next frame's samples.
--
-- spdif_o is a register, toggling only on clocks with ui_tick = '1'.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use work.eq_pkg.all;

entity spdif_tx is
  port (
    clk, rst   : in  std_logic;
    ui_tick    : in  std_logic;                     -- one pulse per UI (128*fs); '1' if clk = 128*fs
    sample_a   : in  sample_t;
    sample_b   : in  sample_t;
    sample_req : out std_logic;                     -- strobe: inputs latched for the frame now starting
    cs_bits    : in  std_logic_vector(39 downto 0); -- channel status 0..39 on both channels; 40..191 = 0
    spdif_o    : out std_logic                      -- registered
  );
end entity;

architecture rtl of spdif_tx is
  signal ui      : unsigned(6 downto 0) := (others => '0');  -- UI of the frame emitted at the next tick
  signal fidx    : unsigned(7 downto 0) := (others => '0');  -- frame number in the block (0..191)
  signal lat_a   : sample_t := (others => '0');
  signal lat_b   : sample_t := (others => '0');
  signal cs_sr   : std_logic_vector(39 downto 0) := (others => '0');
  signal c_cur   : std_logic := '0';                         -- C bit of the current frame
  signal par_a   : std_logic := '0';
  signal par_b   : std_logic := '0';
  signal word    : std_logic_vector(27 downto 0) := (others => '0');  -- slots 4..31, shifted out LSB first
  signal is_z    : std_logic := '1';                         -- current frame uses a Z preamble
  signal lvl     : std_logic := '0';
  signal req     : std_logic := '0';

  function xor_reduce(v : std_logic_vector) return std_logic is
    variable r : std_logic := '0';
  begin
    for i in v'range loop
      r := r xor v(i);
    end loop;
    return r;
  end function;
begin

  sample_req <= req;
  spdif_o    <= lvl;

  process (clk)
    variable u      : unsigned(5 downto 0);   -- UI in the subframe
    variable slot   : unsigned(4 downto 0);
    variable p      : unsigned(2 downto 0);   -- UI in the preamble
    variable tog    : std_logic;
  begin
    if rising_edge(clk) then
      req <= '0';
      -- Parity of slots 4..30 (V = U = 0), registered; inputs settle long before use.
      par_a <= xor_reduce(std_logic_vector(lat_a)) xor c_cur;
      par_b <= xor_reduce(std_logic_vector(lat_b)) xor c_cur;

      if rst = '1' then
        ui    <= (others => '0');
        fidx  <= (others => '0');
        lvl   <= '0';
        is_z  <= '1';
        c_cur <= '0';
        cs_sr <= (others => '0');
        word  <= (others => '0');
      elsif ui_tick = '1' then
        u    := ui(5 downto 0);
        slot := u(5 downto 1);
        p    := u(2 downto 0);

        -- Transition for the UI being emitted now.
        if slot < 4 then
          case p is
            when "000" | "011" => tog := '1';
            when "100"         => tog := is_z and not ui(6);
            when "101"         => tog := (is_z and not ui(6)) or ui(6);
            when "110"         => tog := (not is_z and not ui(6)) or ui(6);
            when "111"         => tog := not is_z and not ui(6);
            when others        => tog := '0';
          end case;
        elsif u(0) = '0' then
          tog := '1';                 -- cell boundary
        else
          tog := word(0);             -- mid-cell transition for a '1'
        end if;
        lvl <= lvl xor tog;

        -- Frame start: latch the samples and this frame's C bit.
        if ui = 0 then
          lat_a <= sample_a;
          lat_b <= sample_b;
          req   <= '1';
          if fidx = 0 then
            is_z  <= '1';
            c_cur <= cs_bits(0);
            cs_sr <= '0' & cs_bits(39 downto 1);
          else
            is_z  <= '0';
            c_cur <= cs_sr(0);
            cs_sr <= '0' & cs_sr(39 downto 1);
          end if;
        end if;

        -- Load the 28 data slots at the last preamble UI, shift after each cell.
        if u = 7 then
          if ui(6) = '0' then
            word <= par_a & c_cur & "00" & std_logic_vector(lat_a);
          else
            word <= par_b & c_cur & "00" & std_logic_vector(lat_b);
          end if;
        elsif slot >= 4 and u(0) = '1' then
          word <= '0' & word(27 downto 1);
        end if;

        ui <= ui + 1;
        if ui = 127 then
          if fidx = 191 then
            fidx <= (others => '0');
          else
            fidx <= fidx + 1;
          end if;
        end if;
      end if;
    end if;
  end process;

end architecture;
