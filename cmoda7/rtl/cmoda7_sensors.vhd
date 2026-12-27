-- Cmod A7 board sensors for eq_board_core's status record (bytes 86..179): the FPGA's XADC
-- (die temperature, VCCINT, VCCAUX, VCCBRAM, and the two DIP analog inputs), the
-- frequencies of the board's 12 MHz and of CFGMCLK, the PLL's lock counters and one of its
-- last 32 lock losses (cmoda7_clock, rtl/common/lock_monitor.vhd), the build identifier and
-- the uptime.
--
-- XADC: continuous sequencer over the calibration, temperature, VCCINT, VCCAUX,
-- VCCBRAM, VAUX4 (DIP pin 15) and VAUX12 (DIP pin 16), each the average of 16 samples;
-- ADC clock = clk / 4 (22.7 MHz at 90.625 MHz; at most 26 MHz). The INIT values are
-- the ones Vivado 2026.2's XADC Wizard generated for these settings (DCLK 98.3077 MHz,
-- the core clock of bring-up step 1 then; 1 MSPS, continuous sequence, 16-sample
-- averaging, calibration on; user temperature and supply alarms off, over-temperature
-- alarm on; 2026-12-11); at 90.625 MHz the same divider gives 0.87 MSPS. After each end
-- of sequence the DRP reader copies the six result registers. On the board DIP pins 15
-- and 16 pass a 2.32 kohm / 1 kohm divider (and 140 ohm, 1 nF) before the XADC, so
-- 3.3 V on pin 15 reads as 0.994 V of the 1 V unipolar range (docs/cmoda7-wiring.md).
--
-- Supplies over a window: for the 3.3 V rail (DIP pin 15), VCCINT, VCCAUX (it powers the
-- PLL) and VCCBRAM the lowest and highest reading, the sum and the number of readings
-- (stat_window) since the last status record: snap marks the clock on which the core copies
-- sens into a record. About 105 readings per 21.3 ms (each the XADC's average of 16 samples).
-- rst does not clear the windows, so the first record after a lock loss still covers the
-- readings from just before it. Lost are only the readings of a record that was being sent when
-- the lock went (it is being sent 1.9 of every 21.3 ms).
--
-- Clock counts: X501 clocks the design (cmoda7_clock) and is the reference here. The board's
-- 12 MHz (from the FT2232HQ, L17) and clk_mon (CFGMCLK) each run a counter (clk_mon's is the
-- lock monitor's `ticks`), which crosses into clk Gray coded (gray_cross; cmoda7.xdc bounds
-- the delays) and is sampled every 2^G_GATE_LOG2 clocks: the difference is that clock's cycles in the gate (0.74 s; about 8.89 M
-- of the 12 MHz). Its frequency = count * clk / gate. Nothing else uses the 12 MHz: without
-- it the count is 0 and the design runs on.
--
-- Build identifier: the git commit the bitstream was built from, read from the FPGA's
-- USR_ACCESS configuration register (USR_ACCESSE2). cmoda7/build.sh sets it as a
-- bitstream property (BITSTREAM.CONFIG.USR_ACCESS), so it is not part of the logic and a
-- new commit changes neither synthesis nor placement. Bits 27..0 = the commit hash's
-- first 7 hex digits, bits 31..28 = x"C" a clean build, x"D" built with uncommitted
-- changes; any other value of bits 31..28 (0 when the property was not set) = unknown.
--
-- Uptime (rtl/common/uptime.vhd): seconds since configuration, which a lock loss does not
-- clear, and seconds since the design's last reset. rst comes only from the PLL's lock,
-- so the second is the time since the last lock loss (or since configuration).
--
-- sens (byte i = sens(8i+7 downto 8i), little-endian fields; status record byte 86 + i):
--   0      b0 XADC results read since the last reset, b1 a counting gate done,
--          b7 always 1: the board has these sensors
--   1      the gate: 2^n clk cycles
--   2..3   temperature     4..5 VAUX12 (DIP pin 16): the latest readings
--   6..7   lock tests ('B' commands) since configuration (mod 65536)
--   8..9   readings in the window (0: none, then the next fields mean nothing)
--   10..13 lowest, highest of VAUX4 (DIP pin 15)   14..17 VCCINT
--   18..21 VCCAUX   22..25 VCCBRAM
--   26..29 sum of VAUX4   30..33 VCCINT   34..37 VCCAUX   38..41 VCCBRAM
--          (readings: XADC result registers, full scale 65536: the 12-bit result in bits
--          15..4)
--   42..45 12 MHz cycles in the last gate   46..49 clk_mon cycles
--   50..53 build identifier (USR_ACCESS, above)
--   54..57 seconds since configuration
--   58..61 seconds since the last reset (lock loss)
--   62..65 PLL lock losses since configuration
--   66..69 watchdog resets of the PLL since configuration
--   70..73 time unlocked at the longest lock loss, clk_mon cycles
--   74..93 one of the last 32 lock losses (lock_monitor's ev): the latest in the first record
--          after a reset, the one before it in the next, and so on, round and round.
--          74..77 its number (0: an empty slot), 78..81 seconds since configuration,
--          82..85 ticks, 86..89 time unlocked, 90..91 watchdog resets, 92..93 b0: a test
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library unisim;
use unisim.vcomponents.all;

use work.selftest_pkg.all;

entity cmoda7_sensors is
  generic (
    G_CLK_HZ    : positive;              -- clk, Hz: the uptime's second
    G_GATE_LOG2 : natural := 26          -- counting gate: 2^n clk cycles
  );
  port (
    clk, rst : in  std_logic;
    clk_ref  : in  std_logic;            -- the board's 12 MHz, after its BUFG
    clk_mon  : in  std_logic;            -- cmoda7_clock: CFGMCLK, after its BUFG
    ticks    : in  unsigned(31 downto 0); -- its cycles (clk_mon domain)
    snap     : in  std_logic;            -- eq_board_core: sens is copied on this clock edge
    n_loss   : in  unsigned(31 downto 0); -- cmoda7_clock (clk domain): lock losses,
    n_wd     : in  unsigned(31 downto 0); -- watchdog resets,
    n_test   : in  unsigned(15 downto 0); -- lock tests,
    max_out  : in  unsigned(31 downto 0); -- the longest loss's time in clk_mon cycles,
    ev       : in  std_logic_vector(159 downto 0); -- and one of the last 32 losses
    up_s     : out unsigned(31 downto 0); -- seconds since configuration, for cmoda7_clock
    vauxp4, vauxn4   : in std_logic;     -- DIP pin 15 (G3 / G2)
    vauxp12, vauxn12 : in std_logic;     -- DIP pin 16 (H2 / J2)
    sens     : out std_logic_vector(8 * LEN_SENS - 1 downto 0)
  );
end entity;

architecture rtl of cmoda7_sensors is
  -- XADC result registers read after each sequence: temperature, VCCINT, VCCAUX,
  -- VCCBRAM, VAUX4, VAUX12
  type addr_arr_t is array (0 to 5) of std_logic_vector(6 downto 0);
  constant ADDRS : addr_arr_t := ("0000000", "0000001", "0000010", "0000110",
                                  "0010100", "0011100");
  type res_arr_t is array (0 to 5) of std_logic_vector(15 downto 0);
  signal res      : res_arr_t := (others => (others => '0'));

  signal vauxp, vauxn : std_logic_vector(15 downto 0);
  signal daddr    : std_logic_vector(6 downto 0) := (others => '0');
  signal den      : std_logic := '0';
  signal dout     : std_logic_vector(15 downto 0);
  signal drdy     : std_logic;
  signal eos      : std_logic;

  type x_st_t is (X_WAIT, X_READ, X_DATA);
  signal x_st     : x_st_t := X_WAIT;
  signal x_idx    : natural range 0 to 5 := 0;
  signal x_tmo    : unsigned(7 downto 0) := (others => '0');
  signal x_ok     : std_logic := '0';
  signal x_new    : std_logic := '0';     -- strobe: res holds a new set of readings

  -- windows over DIP pin 15, VCCINT, VCCAUX, VCCBRAM: their places in res
  type idx_arr_t is array (0 to 3) of natural range 0 to 5;
  constant W_IDX  : idx_arr_t := (4, 1, 2, 3);
  type w16_arr_t is array (0 to 3) of unsigned(15 downto 0);
  type w32_arr_t is array (0 to 3) of unsigned(31 downto 0);
  signal w_n, w_lo, w_hi : w16_arr_t;
  signal w_sum    : w32_arr_t;

  -- clock counts: the free-running counter of clk_ref, then both in clk
  signal cref     : unsigned(31 downto 0) := (others => '0');   -- clk_ref domain
  signal ref_now, ref_last, ref_cnt : unsigned(31 downto 0) := (others => '0');
  signal mon_now, mon_last, mon_cnt : unsigned(31 downto 0) := (others => '0');
  signal gate     : unsigned(G_GATE_LOG2 - 1 downto 0) := (others => '0');
  signal n_gates  : unsigned(1 downto 0) := (others => '0');
  signal cnt_ok   : std_logic := '0';

  signal ua_data  : std_logic_vector(31 downto 0);
  signal build_id : std_logic_vector(31 downto 0) := (others => '0');
  signal up_i, run_s : unsigned(31 downto 0);
begin

  vauxp <= (4 => vauxp4, 12 => vauxp12, others => '0');
  vauxn <= (4 => vauxn4, 12 => vauxn12, others => '0');

  u_xadc : XADC
    generic map (
      INIT_40 => x"1000",                -- 16-sample averaging
      INIT_41 => x"21AE",                -- continuous sequence; calibration on
      INIT_42 => x"0400",                -- ADC clock = DCLK / 4
      INIT_48 => x"4F01",                -- calibration, temperature, VCCINT, VCCAUX, VCCBRAM
      INIT_49 => x"1010",                -- VAUX4, VAUX12
      INIT_4A => x"4700",                -- averaging on: temperature and supplies
      INIT_4B => x"1010",                -- averaging on: VAUX4, VAUX12
      INIT_4C => x"0000", INIT_4D => x"0000",   -- unipolar
      INIT_4E => x"0000", INIT_4F => x"0000",   -- default acquisition time
      INIT_50 => x"B5ED", INIT_51 => x"57E4", INIT_52 => x"A147", INIT_53 => x"CA33",
      INIT_54 => x"A93A", INIT_55 => x"52C6", INIT_56 => x"9555", INIT_57 => x"AE4E",
      INIT_58 => x"5999", INIT_5C => x"5111",   -- alarm limits (the wizard's defaults)
      SIM_DEVICE => "7SERIES")
    port map (
      CONVST => '0', CONVSTCLK => '0', RESET => '0',
      DCLK => clk, DADDR => daddr, DEN => den, DI => (others => '0'), DWE => '0',
      DO => dout, DRDY => drdy,
      VAUXP => vauxp, VAUXN => vauxn, VP => '0', VN => '0',
      ALM => open, BUSY => open, CHANNEL => open, EOC => open, EOS => eos,
      JTAGBUSY => open, JTAGLOCKED => open, JTAGMODIFIED => open, MUXADDR => open,
      OT => open);

  -- DRP reader: after each end of sequence, read the six result registers in turn.
  p_drp : process (clk)
  begin
    if rising_edge(clk) then
      den   <= '0';
      x_new <= '0';
      case x_st is
        when X_WAIT =>
          if eos = '1' then
            x_idx <= 0;
            x_st  <= X_READ;
          end if;
        when X_READ =>
          daddr <= ADDRS(x_idx);
          den   <= '1';
          x_tmo <= (others => '0');
          x_st  <= X_DATA;
        when X_DATA =>
          x_tmo <= x_tmo + 1;
          if drdy = '1' then
            res(x_idx) <= dout;
            if x_idx = 5 then
              x_ok  <= '1';
              x_new <= '1';
              x_st  <= X_WAIT;
            else
              x_idx <= x_idx + 1;
              x_st  <= X_READ;
            end if;
          elsif x_tmo = 255 then           -- no answer: give up, wait for the next sequence
            x_st <= X_WAIT;
          end if;
      end case;
      if rst = '1' then
        x_st <= X_WAIT;
        den  <= '0';
        x_ok <= '0';
      end if;
    end if;
  end process;

  g_win : for i in 0 to 3 generate
    u_win : entity work.stat_window
      port map (
        clk => clk, snap => snap, en => x_new, x => unsigned(res(W_IDX(i))),
        n => w_n(i), lo => w_lo(i), hi => w_hi(i), sum => w_sum(i));
  end generate;

  -- Build identifier: constant from the end of configuration, so one register is enough.
  u_usr : USR_ACCESSE2
    port map (CFGCLK => open, DATA => ua_data, DATAVALID => open);

  p_build : process (clk)
  begin
    if rising_edge(clk) then
      build_id <= ua_data;
    end if;
  end process;

  u_uptime : entity work.uptime
    generic map (G_CLK_HZ => G_CLK_HZ)
    port map (clk => clk, rst => rst, up_s => up_i, run_s => run_s);
  up_s <= up_i;

  -- Clock counts: a counter in each clock's own domain (clk_mon's: ticks), its value
  -- carried into clk.
  p_cref : process (clk_ref)
  begin
    if rising_edge(clk_ref) then
      cref <= cref + 1;
    end if;
  end process;

  u_xref : entity work.gray_cross
    port map (clk_src => clk_ref, cnt => cref, clk_dst => clk, q => ref_now);
  u_xmon : entity work.gray_cross
    port map (clk_src => clk_mon, cnt => ticks, clk_dst => clk, q => mon_now);

  p_gate : process (clk)
  begin
    if rising_edge(clk) then
      gate <= gate + 1;
      if gate = 0 then
        ref_cnt  <= ref_now - ref_last;
        ref_last <= ref_now;
        mon_cnt  <= mon_now - mon_last;
        mon_last <= mon_now;
        if n_gates /= 3 then
          n_gates <= n_gates + 1;
        end if;
        if n_gates /= 0 then             -- the first gate has no start value
          cnt_ok <= '1';
        end if;
      end if;
      if rst = '1' then
        gate    <= (others => '0');
        n_gates <= (others => '0');
        cnt_ok  <= '0';
        ref_cnt <= (others => '0');
        mon_cnt <= (others => '0');
      end if;
    end if;
  end process;

  p_out : process (all)
  begin
    sens(7 downto 0)     <= "100000" & cnt_ok & x_ok;
    sens(15 downto 8)    <= std_logic_vector(to_unsigned(G_GATE_LOG2, 8));
    sens(31 downto 16)   <= res(0);
    sens(47 downto 32)   <= res(5);
    sens(63 downto 48)   <= std_logic_vector(n_test);
    sens(79 downto 64)   <= std_logic_vector(w_n(0));      -- the same in all four
    for i in 0 to 3 loop
      sens(32 * i + 95 downto 32 * i + 80)   <= std_logic_vector(w_lo(i));
      sens(32 * i + 111 downto 32 * i + 96)  <= std_logic_vector(w_hi(i));
      sens(32 * i + 239 downto 32 * i + 208) <= std_logic_vector(w_sum(i));
    end loop;
    sens(367 downto 336) <= std_logic_vector(ref_cnt);
    sens(399 downto 368) <= std_logic_vector(mon_cnt);
    sens(431 downto 400) <= build_id;
    sens(463 downto 432) <= std_logic_vector(up_i);
    sens(495 downto 464) <= std_logic_vector(run_s);
    sens(527 downto 496) <= std_logic_vector(n_loss);
    sens(559 downto 528) <= std_logic_vector(n_wd);
    sens(591 downto 560) <= std_logic_vector(max_out);
    sens(751 downto 592) <= ev;
  end process;

end architecture;
