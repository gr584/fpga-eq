-- Helpers for the board design (eq_board_core): elaboration-time NCO increments,
-- the internal source's per-rate tables, CRC-16, the packet and command constants.
-- The packet format is documented in max1000/README.md ("Test generator and UART link")
-- and parsed by max1000/host/selftest_proto.py. (The dual-sine phase steps are in the
-- generator's tables now: rtl/testgen/testgen_tables_pkg.vhd.)
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

package selftest_pkg is

  -- Internal source rate codes = eq_pkg rate_t codes: 0 = source off, 1..5 = 32 / 44.1 /
  -- 48 / 88.2 / 96 kHz.
  type u32_arr_t is array (0 to 7) of unsigned(31 downto 0);
  type cs_arr_t  is array (0 to 7) of std_logic_vector(39 downto 0);

  function code_fs(code : natural) return natural;

  -- floor(num / den * 2^32) for num < den (restoring long division, elaboration only).
  function ratio_q32(num, den : unsigned(63 downto 0)) return unsigned;

  -- NCO increment for a tick rate of hz * (1 + ppm * 1e-6) from clk_hz: carry rate =
  -- inc / 2^32 * clk_hz.
  function nco_inc(hz : natural; ppm : integer; clk_hz : natural) return unsigned;

  -- Source tables, index = rate code (entry 0 = the 44.1 kHz values).
  function ui_inc_table(ppm : integer; clk_hz : natural) return u32_arr_t;   -- 128 * fs
  function cs_table return cs_arr_t;

  -- CRC-16/CCITT-FALSE (poly 0x1021, MSB first, init 0xFFFF): one byte.
  function crc16_upd(c : std_logic_vector(15 downto 0); d : std_logic_vector(7 downto 0))
    return std_logic_vector;

  -- Packets to the hosts: A5 5A type seq len payload(len) crc_hi crc_lo. Only status
  -- records since format version 3 (the audio packets 'S' / 'A' / 'B' are gone).
  constant PK_SYNC0  : std_logic_vector(7 downto 0) := x"A5";
  constant PK_SYNC1  : std_logic_vector(7 downto 0) := x"5A";
  constant PK_STATUS : std_logic_vector(7 downto 0) := x"54";  -- 'T'
  constant LEN_STATUS : natural := 63;                         -- record = 5 + 63 + 2 = 70 bytes
  constant ST_VERSION : natural := 5;
  -- Board sensors (eq_board_core G_SENSORS, the Cmod A7): the answer to 'V', its own
  -- packet type and sequence counter; the payload comes from the board top as is
  -- (cmoda7/rtl/cmoda7_sensors.vhd; layout in max1000/host/selftest_proto.py, Sensors)
  constant PK_SENS   : std_logic_vector(7 downto 0) := x"56";  -- 'V'
  constant LEN_SENS  : natural := 24;                          -- packet = 5 + 24 + 2 = 31 bytes

  -- Commands (hosts -> FPGA, either port): 5A cmd d0 d1 d2 d3 chk, chk = not (cmd+d0+d1+d2+d3 mod 256)
  constant CMD_SYNC  : std_logic_vector(7 downto 0) := x"5A";
  constant CMD_RATE  : std_logic_vector(7 downto 0) := x"52";  -- 'R' d = rate code 0..5
  constant CMD_UIINC : std_logic_vector(7 downto 0) := x"55";  -- 'U' d0..d3 = NCO increment (LE)
  constant CMD_STATUS : std_logic_vector(7 downto 0) := x"54"; -- 'T' send a status record now (flagged)
  constant CMD_CLEAR : std_logic_vector(7 downto 0) := x"43";  -- 'C' clear the error counters
  constant CMD_NONAUD : std_logic_vector(7 downto 0) := x"4E"; -- 'N' d0 bit 0 = source sends CS bit 1 (non-audio)
  constant CMD_GLITCH : std_logic_vector(7 downto 0) := x"47"; -- 'G' one 2-clock glitch on the source line
  constant CMD_INPUT : std_logic_vector(7 downto 0) := x"49";  -- 'I' d = 1 J6-1, 2 J6-7, 3 generator
  constant CMD_SENS  : std_logic_vector(7 downto 0) := x"56";  -- 'V' send a sensor packet (G_SENSORS only)
  -- EQ (rtl/eq/eq_ctl.vhd on the Cmod A7, max1000/rtl/eq/eq_ctl_m10.vhd on the MAX1000):
  -- an upload is A, then one D per word of the whole bank in address order (1024 words
  -- on the Cmod A7, 256 on the MAX1000), then X with the CRC-32 of the words
  constant CMD_EQ_START  : std_logic_vector(7 downto 0) := x"41";  -- 'A' d0 bit 0 = clear; A7: d7..4 fade, d31..16 warm-up
  constant CMD_EQ_WORD   : std_logic_vector(7 downto 0) := x"44";  -- 'D' d = one coefficient word
  constant CMD_EQ_COMMIT : std_logic_vector(7 downto 0) := x"58";  -- 'X' d = CRC-32 of the upload
  constant CMD_EQ_BYPASS : std_logic_vector(7 downto 0) := x"59";  -- 'Y' d0 bit 0 = bypass (on after reset); A7: d7..4 fade
  -- Any other letter goes to the test-signal generator (testgen_pkg: W F L S E K).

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
