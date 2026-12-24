-- uptime: up_s counts seconds from configuration through resets, run_s from the last
-- reset. One "second" is 10 clocks here.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library vunit_lib;
context vunit_lib.vunit_context;

entity tb_uptime is
  generic (runner_cfg : string);
end entity;

architecture sim of tb_uptime is
  constant N   : positive := 10;
  constant T   : time := 10 ns;
  signal clk   : std_logic := '0';
  signal rst   : std_logic := '1';
  signal up_s, run_s : unsigned(31 downto 0);
begin
  clk <= not clk after T / 2;

  dut : entity work.uptime
    generic map (G_CLK_HZ => N)
    port map (clk => clk, rst => rst, up_s => up_s, run_s => run_s);

  p_main : process
    -- wait for n rising edges, then until the outputs have settled
    procedure clocks(n : natural) is
    begin
      for i in 1 to n loop
        wait until rising_edge(clk);
      end loop;
      wait for 1 ps;
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    while test_suite loop
      if run("seconds") then
        check_equal(up_s, 0, "up_s at configuration");
        clocks(3);
        rst <= '0';
        clocks(N - 4);                    -- 9 edges in all
        check_equal(up_s, 0, "one clock before the first second");
        clocks(1);
        check_equal(up_s, 1, "after exactly one second");
        clocks(1);
        check_equal(run_s, 1, "run_s follows one clock later");
        clocks(5 * N - 1);
        check_equal(up_s, 6, "six seconds");
      elsif run("reset_keeps_uptime") then
        clocks(3);
        rst <= '0';
        clocks(7 * N);
        check_equal(up_s, 7, "up_s before the reset");
        check_equal(run_s, 7, "run_s before the reset");
        rst <= '1';
        clocks(3 * N);
        check_equal(up_s, 10, "up_s goes on in reset");
        check_equal(run_s, 0, "run_s is 0 in reset");
        rst <= '0';
        clocks(4 * N);
        check_equal(up_s, 14, "up_s after the reset");
        check_equal(run_s, 4, "run_s counts from the reset");
      end if;
    end loop;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 1 ms);
end architecture;
