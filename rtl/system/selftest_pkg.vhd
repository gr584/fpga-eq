-- Helpers for the board design (eq_board_core): elaboration-time NCO increments,
-- the internal source's per-rate tables, CRC-16, the packet and command constants.
-- The packet format is documented in docs/uart-link.md ("Commands", "Record format")
-- and parsed by host/selftest_proto.py. (The dual-sine phase steps are in the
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

  -- Packets to the hosts: A5 5A type seq len payload(len) crc_hi crc_lo. The only type is
  -- the status record; its layout is at eq_board_core's st_arr process. Byte 0 is the
  -- format version in every format from 6 on.
  constant PK_SYNC0  : std_logic_vector(7 downto 0) := x"A5";
  constant PK_SYNC1  : std_logic_vector(7 downto 0) := x"5A";
  constant PK_STATUS : std_logic_vector(7 downto 0) := x"54";  -- 'T'
  constant LEN_STATUS : natural := 232;                        -- packet = 5 + 232 + 2 = 239 bytes
  constant ST_VERSION : natural := 12;
  -- The record's last bytes: the board sensors, from the board top (cmoda7_sensors.vhd)
  constant LEN_SENS  : natural := 94;

  -- Commands (hosts -> FPGA, either port): 5A cmd d0 d1 d2 d3 chk, chk = not (cmd+d0+d1+d2+d3 mod 256)
  constant CMD_SYNC  : std_logic_vector(7 downto 0) := x"5A";
  constant CMD_RATE  : std_logic_vector(7 downto 0) := x"52";  -- 'R' d = rate code 0..5
  constant CMD_UIINC : std_logic_vector(7 downto 0) := x"55";  -- 'U' d0..d3 = NCO increment (LE)
  constant CMD_STATUS : std_logic_vector(7 downto 0) := x"54"; -- 'T' send a status record now (flagged)
  constant CMD_CLEAR : std_logic_vector(7 downto 0) := x"43";  -- 'C' clear the error counters
  constant CMD_NONAUD : std_logic_vector(7 downto 0) := x"4E"; -- 'N' d0 bit 0 = source sends CS bit 1 (non-audio)
  constant CMD_GLITCH : std_logic_vector(7 downto 0) := x"47"; -- 'G' one 2-clock glitch on the source line
  constant CMD_INPUT : std_logic_vector(7 downto 0) := x"49";  -- 'I' d = 1 DIP 36, 2 DIP 21, 3 generator,
                                                               -- 16#13# generator, resampler bypassed
  constant CMD_IDLE  : std_logic_vector(7 downto 0) := x"69";  -- 'i' d = 1: optical output off without an input, 0: always on
  constant CMD_LOCKTST : std_logic_vector(7 downto 0) := x"42"; -- 'B' d = 1..2^24 - 1: test, hold the PLL in
                                                               -- reset for d cycles of the board top's clk_mon
  -- EQ (rtl/eq/eq_ctl.vhd): an upload is A, then one D per word of the whole bank in
  -- address order (2^(G_EQ_STAGE_LOG2 + 5) words: 1024 with 32 biquads per channel),
  -- then X with the CRC-32 of the words
  constant CMD_EQ_START  : std_logic_vector(7 downto 0) := x"41";  -- 'A' d0 bit 0 = clear, bit 1 = load only, d7..4 fade, d31..16 warm-up
  constant CMD_EQ_WORD   : std_logic_vector(7 downto 0) := x"44";  -- 'D' d = one coefficient word
  constant CMD_EQ_COMMIT : std_logic_vector(7 downto 0) := x"58";  -- 'X' d = CRC-32 of the upload
  constant CMD_EQ_TAP    : std_logic_vector(7 downto 0) := x"59";  -- 'Y' d1..0 = tap (0 chain, 1 dry, 2 FIR only), d7..4 fade
  constant CMD_EQ_SWITCH : std_logic_vector(7 downto 0) := x"56";  -- 'V' d0 = the slot to play, d7..4 fade
  -- FIR bank: H, then one J per word of the taps (2 N 18 / 32 words), then Z
  constant CMD_FIR_OPEN  : std_logic_vector(7 downto 0) := x"48";  -- 'H' d = bank 0 or 1
  constant CMD_FIR_WORD  : std_logic_vector(7 downto 0) := x"4A";  -- 'J' d = 32 bits of the tap stream
  constant CMD_FIR_SEAL  : std_logic_vector(7 downto 0) := x"5A";  -- 'Z' d = CRC-32 of the H word and the J words
  constant CMD_MUTE   : std_logic_vector(7 downto 0) := x"4D";     -- 'M' d0 bit 0 = mute, d7..4 fade (kept through a reset)
  -- Any other letter goes to the test-signal generator (testgen_pkg: W F L S E K P O).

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
