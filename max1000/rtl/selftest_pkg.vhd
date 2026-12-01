-- Helpers for the MAX1000 self-test (max1000_selftest_top / selftest_core): elaboration-
-- time NCO increments, the source's per-rate tables, CRC-16 and the stream constants.
-- The stream format is documented in max1000/README.md ("Self-test") and parsed by
-- max1000/host/selftest_proto.py.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

package selftest_pkg is

  -- Source rate codes = eq_pkg rate_t codes: 0 = source off, 1..5 = 32 / 44.1 / 48 /
  -- 88.2 / 96 kHz.
  type u32_arr_t is array (0 to 7) of unsigned(31 downto 0);
  type u12_arr_t is array (0 to 7) of unsigned(11 downto 0);
  type cs_arr_t  is array (0 to 7) of std_logic_vector(39 downto 0);

  function code_fs(code : natural) return natural;

  -- floor(num / den * 2^32) for num < den (restoring long division, elaboration only).
  function ratio_q32(num, den : unsigned(63 downto 0)) return unsigned;

  -- NCO increment for a tick rate of hz * (1 + ppm * 1e-6) from clk_hz: carry rate =
  -- inc / 2^32 * clk_hz.
  function nco_inc(hz : natural; ppm : integer; clk_hz : natural) return unsigned;

  -- Source tables, index = rate code (entry 0 = the 44.1 kHz values).
  function ui_inc_table(ppm : integer; clk_hz : natural) return u32_arr_t;   -- 128 * fs
  function tone_k_table(f_hz : natural) return u12_arr_t;                    -- phase step
  function cs_table return cs_arr_t;

  -- CRC-16/CCITT-FALSE (poly 0x1021, MSB first, init 0xFFFF): one byte.
  function crc16_upd(c : std_logic_vector(15 downto 0); d : std_logic_vector(7 downto 0))
    return std_logic_vector;

  -- Stream packets: A5 5A type seq len payload(len) crc_hi crc_lo
  constant PK_SYNC0  : std_logic_vector(7 downto 0) := x"A5";
  constant PK_SYNC1  : std_logic_vector(7 downto 0) := x"5A";
  constant PK_STEREO : std_logic_vector(7 downto 0) := x"53";  -- 'S'
  constant PK_MONO_A : std_logic_vector(7 downto 0) := x"41";  -- 'A'
  constant PK_MONO_B : std_logic_vector(7 downto 0) := x"42";  -- 'B'
  constant PK_STATUS : std_logic_vector(7 downto 0) := x"54";  -- 'T'
  constant PK_FRAMES : natural := 16;                          -- output frames per audio packet
  constant LEN_STEREO : natural := PK_FRAMES * 6 + 1;          -- 97
  constant LEN_MONO   : natural := PK_FRAMES * 3 + 1;          -- 49
  constant LEN_STATUS : natural := 42;
  constant ST_VERSION : natural := 1;

  -- Commands (PC -> FPGA): 5A cmd d0 d1 d2 d3 chk, chk = not (cmd+d0+d1+d2+d3 mod 256)
  constant CMD_SYNC  : std_logic_vector(7 downto 0) := x"5A";
  constant CMD_RATE  : std_logic_vector(7 downto 0) := x"52";  -- 'R' d0 = rate code
  constant CMD_UIINC : std_logic_vector(7 downto 0) := x"55";  -- 'U' d0..d3 = NCO increment (LE)
  constant CMD_MODE  : std_logic_vector(7 downto 0) := x"4D";  -- 'M' d0 = 0 stereo, 1 A, 2 B, 3 status only
  constant CMD_CLEAR : std_logic_vector(7 downto 0) := x"43";  -- 'C' clear the error counters
  constant CMD_NONAUD : std_logic_vector(7 downto 0) := x"4E"; -- 'N' d0 bit 0 = source sends CS bit 1 (non-audio)
  constant CMD_GLITCH : std_logic_vector(7 downto 0) := x"47"; -- 'G' one 2-clock glitch on the source line

end package;

package body selftest_pkg is

  function code_fs(code : natural) return natural is
  begin
    case code is
      when 1      => return 32000;
      when 3      => return 48000;
      when 4      => return 88200;
      when 5      => return 96000;
      when others => return 44100;
    end case;
  end function;

  function ratio_q32(num, den : unsigned(63 downto 0)) return unsigned is
    variable r : unsigned(64 downto 0) := '0' & num;
    variable d : unsigned(64 downto 0) := '0' & den;
    variable q : unsigned(31 downto 0) := (others => '0');
  begin
    for i in 31 downto 0 loop
      r := r(63 downto 0) & '0';
      if r >= d then
        q(i) := '1';
        r    := r - d;
      end if;
    end loop;
    return q;
  end function;

  function nco_inc(hz : natural; ppm : integer; clk_hz : natural) return unsigned is
    variable num, den : unsigned(63 downto 0);
  begin
    num := to_unsigned(hz, 32) * to_unsigned(1_000_000 + ppm, 32);
    den := to_unsigned(clk_hz, 32) * to_unsigned(1_000_000, 32);
    return ratio_q32(num, den);
  end function;

  function ui_inc_table(ppm : integer; clk_hz : natural) return u32_arr_t is
    variable t : u32_arr_t;
  begin
    for c in 0 to 7 loop
      t(c) := nco_inc(128 * code_fs(c), ppm, clk_hz);
    end loop;
    return t;
  end function;

  -- Nearest odd integer to f * 4096 / fs: the tone visits every table entry.
  function tone_k_table(f_hz : natural) return u12_arr_t is
    variable t : u12_arr_t;
  begin
    for c in 0 to 7 loop
      t(c) := to_unsigned(2 * ((f_hz * 4096) / (2 * code_fs(c))) + 1, 12);
    end loop;
    return t;
  end function;

  -- Consumer PCM, copying permitted (bit 2), fs code bits 24..27, 24-bit words
  -- (bits 32, 33, 35), as in eq_rx_asrc.
  function cs_table return cs_arr_t is
    variable t : cs_arr_t;
  begin
    for c in 0 to 7 loop
      t(c) := (2 => '1', 32 => '1', 33 => '1', 35 => '1', others => '0');
      case c is
        when 1 => t(c)(24) := '1'; t(c)(25) := '1';   -- 32 kHz   1100
        when 3 => t(c)(25) := '1';                    -- 48 kHz   0100
        when 4 => t(c)(27) := '1';                    -- 88.2 kHz 0001
        when 5 => t(c)(25) := '1'; t(c)(27) := '1';   -- 96 kHz   0101
        when others => null;                          -- 44.1 kHz 0000
      end case;
    end loop;
    return t;
  end function;

  function crc16_upd(c : std_logic_vector(15 downto 0); d : std_logic_vector(7 downto 0))
    return std_logic_vector is
    variable r : std_logic_vector(15 downto 0) := c;
  begin
    for i in 7 downto 0 loop
      if (r(15) xor d(i)) = '1' then
        r := (r(14 downto 0) & '0') xor x"1021";
      else
        r := r(14 downto 0) & '0';
      end if;
    end loop;
    return r;
  end function;

end package body;
