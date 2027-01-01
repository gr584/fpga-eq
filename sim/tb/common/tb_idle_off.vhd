-- idle_off: off after exactly G_OFF_MS of `active` low without a break. One "millisecond" is
-- 10 clocks here, the limit 5 of them.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library vunit_lib;
context vunit_lib.vunit_context;

entity tb_idle_off is
  generic (runner_cfg : string);
end entity;

architecture sim of tb_idle_off is
  constant LIMIT : positive := 5 * 10;    -- clocks
  signal clk     : std_logic := '0';
  signal rst     : std_logic := '1';
  signal active  : std_logic := '0';
  signal off     : std_logic;
begin
  clk <= not clk after 5 ns;

  dut : entity work.idle_off
    generic map (G_CLK_HZ => 10_000, G_OFF_MS => 5)
    port map (clk => clk, rst => rst, active => active, off => off);

  p_main : process
    procedure clocks(n : natural) is
    begin
      for i in 1 to n loop
        wait until rising_edge(clk);
      end loop;
      wait for 1 ps;
    end procedure;
    -- n clocks, the output at `level` after each
    procedure hold(n : natural; level : std_logic; what : string) is
    begin
      for i in 1 to n loop
        clocks(1);
        check_equal(off, level, what);
      end loop;
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    while test_suite loop
      check_equal(off, '0', "on at configuration");
      hold(2 * LIMIT, '0', "on in reset");
      rst <= '0';
      if run("never_active") then
        hold(LIMIT - 1, '0', "on until the limit");
        hold(3 * LIMIT, '1', "off from the limit on");
      elsif run("active_then_idle") then
        active <= '1';
        hold(3 * LIMIT, '0', "on while active");
        active <= '0';
        hold(LIMIT - 1, '0', "on until the limit");
        hold(3 * LIMIT, '1', "off from the limit on");
        active <= '1';
        hold(2 * LIMIT, '0', "on with the next clock");
        active <= '0';
        hold(LIMIT - 1, '0', "the whole time again");
        hold(1, '1', "then off");
      elsif run("a_break_starts_again") then
        for i in 1 to 4 loop
          active <= '0';
          hold(LIMIT - 1, '0', "a clock short of the limit");
          active <= '1';
          hold(1, '0', "one clock active");
        end loop;
        active <= '0';
        hold(LIMIT - 1, '0', "on until the limit");
        hold(1, '1', "off");
      elsif run("reset_turns_on") then
        hold(LIMIT - 1, '0', "on until the limit");
        hold(5, '1', "off");
        rst <= '1';
        hold(3, '0', "on in reset");
        rst <= '0';
        hold(LIMIT - 1, '0', "the whole time again");
        hold(1, '1', "off");
      end if;
    end loop;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 1 ms);
end architecture;
