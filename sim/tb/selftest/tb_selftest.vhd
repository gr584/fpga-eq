-- Simulation of the MAX1000 self-test core (max1000/rtl/selftest_core.vhd, the PLL and
-- the reset of max1000_selftest_top replaced by the testbench clock and reset).
--
-- The core's UART output is received here with ideal bit timing (6 Mbaud, sampled in
-- the middle of each bit, stop bit checked) and written to uart.txt, one byte per line
-- (decimal). The VUnit post_check (vunit_cfg.py) parses it with the host's parser
-- (max1000/host/selftest_proto.py) and checks packets, status and audio.
--
-- Tests:
--   default   source at G_FS_CODE / G_PPM from reset, no commands
--   commands  at 0.2 ms: a command with a bad checksum, then 'R' G_CMD_RATE; at
--             G_MONO_US: 'M' 1 (channel A only)
--   robust    3 x 'G' (one glitch each) 0.6 ms apart from G_GL_US; 'N' 1 (non-audio)
--             at G_NA_ON_US, 'N' 0 at G_NA_OFF_US
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

library eq;

entity tb_selftest is
  generic (
    runner_cfg  : string;
    output_path : string;
    G_FS_CODE   : natural := 2;
    G_PPM       : integer := 150;
    G_CMD_RATE  : natural := 5;
    G_MONO_US   : natural := 9000;
    G_RUN_US    : natural := 11000;
    G_GL_US     : natural := 6000;
    G_NA_ON_US  : natural := 8000;
    G_NA_OFF_US : natural := 14000;
    G_KP_LAST   : natural := 10;
    G_DWELL_OFS : natural := 1
  );
end entity;

architecture tb of tb_selftest is
  constant CLK_HZ  : natural := 98_304_000;
  constant T_CLK   : real := 1.0e15 / real(CLK_HZ);   -- fs
  constant BAUD    : natural := 6_000_000;
  constant T_BIT   : time := 1 sec / BAUD;

  signal clk       : std_logic := '0';
  signal rst       : std_logic := '1';
  signal uart_rxd  : std_logic := '1';
  signal uart_txd  : std_logic;
  signal spdif_out : std_logic;
  signal test_out  : std_logic;
  signal led       : std_logic_vector(7 downto 0);
  signal done      : boolean := false;
  signal n_bytes   : natural := 0;
  signal n_ferr    : natural := 0;
begin

  p_clk : process
    variable k : real := 0.0;
  begin
    k := k + 1.0;
    wait for (1 fs * (k * T_CLK)) - now;
    clk <= '1';
    wait for (1 fs * ((k + 0.5) * T_CLK)) - now;
    clk <= '0';
  end process;

  dut : entity eq.selftest_core
    generic map (
      G_CLK_HZ => CLK_HZ, G_FS_CODE => G_FS_CODE, G_PPM => G_PPM, G_BAUD => BAUD,
      G_STATUS_LOG2 => 7, G_BTN_LOG2 => 4, G_HEART_BIT => 4,
      G_KP_LAST => G_KP_LAST, G_DWELL_OFS => G_DWELL_OFS, G_LOCK_KP => 6)
    port map (
      clk => clk, rst => rst, uart_rxd => uart_rxd, uart_txd => uart_txd, btn_n => '1',
      spdif_out => spdif_out, test_out => test_out, led => led);

  -- UART receiver (ideal timing) -> uart.txt
  p_urx : process
    file f       : text;
    variable l   : line;
    variable b   : std_logic_vector(7 downto 0);
  begin
    file_open(f, output_path & "uart.txt", write_mode);
    loop
      wait until uart_txd = '0' or done;
      exit when done;
      wait for T_BIT / 2;
      if uart_txd /= '0' then
        n_ferr <= n_ferr + 1;              -- glitch
      else
        for i in 0 to 7 loop
          wait for T_BIT;
          b(i) := uart_txd;
        end loop;
        wait for T_BIT;
        if uart_txd /= '1' then
          n_ferr <= n_ferr + 1;            -- framing error: byte not logged
        else
          write(l, to_integer(unsigned(b)));
          writeline(f, l);
          n_bytes <= n_bytes + 1;
        end if;
      end if;
    end loop;
    file_close(f);
    wait;
  end process;

  p_main : process
    procedure send_byte(v : natural) is
      variable b : std_logic_vector(7 downto 0) := std_logic_vector(to_unsigned(v, 8));
    begin
      uart_rxd <= '0';
      wait for T_BIT;
      for i in 0 to 7 loop
        uart_rxd <= b(i);
        wait for T_BIT;
      end loop;
      uart_rxd <= '1';
      wait for T_BIT;
    end procedure;
    -- 5A cmd d0 0 0 0 chk
    procedure send_cmd(cmd : character; d0 : natural; bad : boolean := false) is
      variable s : natural;
    begin
      s := (character'pos(cmd) + d0) mod 256;
      send_byte(16#5A#);
      send_byte(character'pos(cmd));
      send_byte(d0);
      send_byte(0);
      send_byte(0);
      send_byte(0);
      if bad then
        send_byte(s);
      else
        send_byte(255 - s);
      end if;
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    rst <= '1';
    wait for 1 us;
    wait until rising_edge(clk);
    rst <= '0';
    if run("default") then
      wait for G_RUN_US * 1 us;
    elsif run("commands") then
      wait for 200 us;
      send_cmd('R', G_CMD_RATE, bad => true);
      send_cmd('R', G_CMD_RATE);
      wait for (G_MONO_US - 200) * 1 us;
      send_cmd('M', 1);
      wait for (G_RUN_US - G_MONO_US) * 1 us;
    elsif run("robust") then
      wait for G_GL_US * 1 us;
      for i in 1 to 3 loop
        send_cmd('G', 0);
        wait for 600 us;
      end loop;
      wait for (G_NA_ON_US * 1 us) - now;
      send_cmd('N', 1);
      wait for (G_NA_OFF_US - G_NA_ON_US) * 1 us;
      send_cmd('N', 0);
      wait for (G_RUN_US - G_NA_OFF_US) * 1 us;
    end if;
    -- LEDs: rx locked, tracker locked, unmuted, source on
    check_equal(led(0), '1', "LED1 rx locked");
    check_equal(led(1), '1', "LED2 tracker locked");
    check_equal(led(2), '1', "LED3 unmuted");
    check_equal(led(6), '1', "LED7 source on");
    info("UART bytes received: " & integer'image(n_bytes) & ", framing errors: "
         & integer'image(n_ferr));
    check_equal(n_ferr, 0, "UART framing errors");
    done <= true;
    wait for 10 ns;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 100 ms);

end architecture;
