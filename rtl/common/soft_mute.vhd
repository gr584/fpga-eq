-- Mute with a short fade: a gain that ramps in a straight line between 1 and 0, one step
-- per sample, on both channels ('M', docs/uart-link.md#commands).
--
--   set      one-clock strobe with data: bit 0 = mute, bits 7..4 = fade code (the whole way
--            takes 2^code samples; code 0: at once, with the next sample). Taken at any time;
--            during a fade the gain turns round where it is.
--   audio    in_valid with in_a / in_b (they may change on the next clock); out_a / out_b
--            and out_valid 6 clocks later, held until the next sample. in_valid at most every
--            8 clocks.
--   status   st_mute: the setting; st_fade: the gain is not there yet; st_rst: the mute is the
--            reset's, nobody has set anything since
--
-- out = floor((in * g + 2^15) / 2^16), g = 0 .. 2^16: at g = 2^16 the output is the input bit
-- for bit, at g = 0 it is 0.
--
-- After configuration and rst (on the Cmod A7: a loss of the PLL's lock) it is muted, at once: the
-- rest of the design starts from its defaults then, without the EQ and its preamp, so the box stays
-- silent until a host has restored the settings and sets it.
--
-- Portable VHDL-2008 subset (tools/vivado_check.sh); one multiplier for both channels.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;

entity soft_mute is
  port (
    clk, rst  : in  std_logic;
    set       : in  std_logic;
    data      : in  std_logic_vector(31 downto 0);
    in_valid  : in  std_logic;
    in_a      : in  sample_t;
    in_b      : in  sample_t;
    out_valid : out std_logic;
    out_a     : out sample_t;
    out_b     : out sample_t;
    st_mute   : out std_logic;
    st_fade   : out std_logic;
    st_rst    : out std_logic
  );
end entity;

architecture rtl of soft_mute is
  constant GF   : natural := 16;                                  -- fraction bits of the gain
  constant FULL : unsigned(GF downto 0) := (GF => '1', others => '0');
  constant PW   : natural := SAMPLE_W + GF + 2;

  signal mute_r : std_logic := '1';
  signal rst_r  : std_logic := '1';       -- not set since the reset
  signal code   : unsigned(3 downto 0) := (others => '0');
  signal g      : unsigned(GF downto 0) := (others => '0');

  signal v      : std_logic_vector(5 downto 1) := (others => '0');  -- v(i): i clocks after in_valid
  signal xa, xb : sample_t := (others => '0');
  signal opx    : sample_t := (others => '0');
  signal opg    : signed(GF + 1 downto 0) := (others => '0');
  signal p1, p2 : signed(PW - 1 downto 0) := (others => '0');
  signal ya     : sample_t := (others => '0');
  signal oa, ob : sample_t := (others => '0');
  signal ovld   : std_logic := '0';
begin

  p_gain : process (clk)
    variable step : unsigned(GF downto 0);
  begin
    if rising_edge(clk) then
      if set = '1' then
        mute_r <= data(0);
        rst_r  <= '0';
        code   <= unsigned(data(7 downto 4));
      end if;
      step := shift_right(FULL, to_integer(code));
      if in_valid = '1' then
        if mute_r = '1' then
          if g > step then g <= g - step; else g <= (others => '0'); end if;
        else
          if g < FULL - step then g <= g + step; else g <= FULL; end if;
        end if;
      end if;
      if rst = '1' then
        mute_r <= '1';
        rst_r  <= '1';
        g      <= (others => '0');
      end if;
    end if;
  end process;

  p_dp : process (clk)
  begin
    if rising_edge(clk) then
      v    <= v(4 downto 1) & in_valid;
      ovld <= '0';
      if in_valid = '1' then
        xa <= in_a;
        xb <= in_b;
      end if;
      -- operands: A, then B, with the gain of this sample
      if v(1) = '1' then opx <= xa; else opx <= xb; end if;
      opg <= signed('0' & g);
      p1  <= opx * opg;
      p2  <= p1 + to_signed(2 ** (GF - 1), PW);
      if v(4) = '1' then
        ya <= p2(SAMPLE_W + GF - 1 downto GF);
      end if;
      if v(5) = '1' then
        oa   <= ya;
        ob   <= p2(SAMPLE_W + GF - 1 downto GF);
        ovld <= '1';
      end if;
      if rst = '1' then
        v    <= (others => '0');
        oa   <= (others => '0');
        ob   <= (others => '0');
        ovld <= '0';
      end if;
    end if;
  end process;

  out_valid <= ovld;
  out_a     <= oa;
  out_b     <= ob;
  st_mute   <= mute_r;
  st_rst    <= rst_r;
  st_fade   <= '1' when (mute_r = '1' and g /= 0) or (mute_r = '0' and g /= FULL) else '0';

end architecture;
