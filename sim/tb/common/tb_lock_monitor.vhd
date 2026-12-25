-- lock_monitor with lock_sync and gray_cross, wired as in cmoda7_clock: the reset in clk is
-- held while unlocked and for 256 clk cycles after.
--
-- clk_mon 15 ns, clk 11 ns (so neither divides the other); clk can be stopped, as the PLL's
-- output may be while it is unlocked. The watchdog's patience is 2^8 cycles here.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

library vunit_lib;
context vunit_lib.vunit_context;

entity tb_lock_monitor is
  generic (runner_cfg : string);
end entity;

architecture sim of tb_lock_monitor is
  constant T_MON : time := 15 ns;
  constant T_CLK : time := 11 ns;
  constant WD    : natural := 256;
  constant PULSE : natural := 32;

  signal clk_mon  : std_logic := '0';
  signal clk      : std_logic := '0';
  signal clk_on   : boolean := true;
  signal lock_a   : std_logic := '0';
  signal pll_rst  : std_logic;
  signal lk       : std_logic;
  signal rst      : std_logic := '1';
  signal rst_cnt  : unsigned(7 downto 0) := (others => '0');
  signal tst_go   : std_logic := '0';
  signal tst_len  : unsigned(23 downto 0) := (others => '0');
  signal n_loss, n_wd, last_out, max_out : unsigned(31 downto 0);
  signal n_test   : unsigned(15 downto 0);
  signal n_rst    : natural := 0;          -- clk_mon edges with pll_rst high
  signal n_puls   : natural := 0;          -- its rising edges
  signal n_core   : natural := 0;          -- resets of the core started
begin
  clk_mon <= not clk_mon after T_MON / 2;

  p_clk : process
  begin
    if clk_on then
      clk <= '1';
      wait for T_CLK / 2;
      clk <= '0';
      wait for T_CLK - T_CLK / 2;
    else
      wait until clk_on;
    end if;
  end process;

  u_lk : entity work.lock_sync
    port map (clk => clk, lock_a => lock_a, lk => lk);

  p_rst : process (clk)
  begin
    if rising_edge(clk) then
      if lk = '0' then
        rst_cnt <= (others => '0');
        rst     <= '1';
        if rst = '0' then n_core <= n_core + 1; end if;
      elsif rst_cnt /= 255 then
        rst_cnt <= rst_cnt + 1;
      else
        rst <= '0';
      end if;
    end if;
  end process;

  dut : entity work.lock_monitor
    generic map (G_WD_LOG2 => 8, G_WD_PULSE => PULSE)
    port map (
      clk_mon => clk_mon, lock_a => lock_a, pll_rst => pll_rst, clk => clk, rst => rst,
      tst_go => tst_go, tst_len => tst_len, n_loss => n_loss, n_wd => n_wd,
      n_test => n_test, last_out => last_out, max_out => max_out);

  p_cnt : process (clk_mon)
    variable q : std_logic := '0';
  begin
    if rising_edge(clk_mon) then
      if pll_rst = '1' then n_rst <= n_rst + 1; end if;
      if pll_rst = '1' and q = '0' then n_puls <= n_puls + 1; end if;
      q := pll_rst;
    end if;
  end process;

  p_main : process
    -- LOCKED low for d
    procedure dip(d : time) is
    begin
      lock_a <= '0';
      wait for d;
      lock_a <= '1';
    end procedure;
    procedure settle is
    begin
      wait for 400 * T_CLK;
      wait until falling_edge(clk);
    end procedure;
    -- an outage of d shown as cycles of clk_mon: 1 to 3 too long
    procedure check_time(got : unsigned; d : time; what : string) is
      constant c : natural := d / T_MON;
      variable g : natural;
    begin
      g := to_integer(got);
      check(g >= c + 1 and g <= c + 3,
            what & ": " & integer'image(g) & " cycles for " & integer'image(c));
    end procedure;
    procedure request(n : positive) is
    begin
      wait until falling_edge(clk);
      tst_len <= to_unsigned(n, 24);
      tst_go  <= '1';
      wait until falling_edge(clk);
      tst_go  <= '0';
      tst_len <= (others => '1');           -- only the strobe's cycle counts
    end procedure;
    variable n0, p0 : natural;
  begin
    test_runner_setup(runner, runner_cfg);
    while test_suite loop
      if run("first_lock_is_no_loss") then
        wait for 100 * T_MON;
        lock_a <= '1';
        settle;
        check_equal(rst, '0', "the core runs");
        check_equal(n_loss, 0, "losses");
        check_equal(n_wd, 0, "watchdog resets");
        check_equal(last_out, 0, "last outage: the time before the first lock is none");
        check_equal(max_out, 0, "longest outage");

      elsif run("losses_and_times") then
        lock_a <= '1';
        settle;
        dip(100 * T_MON);
        settle;
        check_equal(n_loss, 1, "one loss");
        check_time(last_out, 100 * T_MON, "last");
        check_time(max_out, 100 * T_MON, "longest");
        dip(20 * T_MON);
        settle;
        check_equal(n_loss, 2, "two losses");
        check_time(last_out, 20 * T_MON, "last, shorter");
        check_time(max_out, 100 * T_MON, "longest stays");
        dip(200 * T_MON);
        settle;
        check_equal(n_loss, 3, "three losses");
        check_time(max_out, 200 * T_MON, "longest, new");
        check_equal(n_wd, 0, "no watchdog reset");
        check_equal(n_core, 3, "resets of the core");

      elsif run("dip_shorter_than_a_cycle") then
        lock_a <= '1';
        settle;
        -- at every position against clk (settle ends on its falling edge, the rising one is at
        -- 5.5 ns) and against clk_mon, whose phase moves on from dip to dip
        for i in 1 to 165 loop
          wait for (i mod 11) * 1 ns;
          dip(1 ns);
          settle;
          check_equal(n_loss, i, "every short dip is a loss");
          check_equal(n_core, i, "and resets the core");
          check_equal(rst, '0', "the core runs again");
          check(last_out >= 2 and last_out <= 3, "a short dip lasts 2 or 3 cycles");
        end loop;

      elsif run("core_clock_stopped") then
        lock_a <= '1';
        settle;
        clk_on <= false;                    -- the clock stops, then the lock dips
        wait for 50 * T_MON;
        dip(1 ns);
        wait for 50 * T_MON;
        check_equal(rst, '0', "no clock, no reset yet");
        clk_on <= true;
        wait for 6 * T_CLK;
        check_equal(rst, '1', "reset once the clock is back");
        settle;
        check_equal(n_loss, 1, "the loss was counted without the core's clock");
        clk_on <= false;                    -- long enough for the watchdog
        dip((3 * (WD + PULSE) + 100) * T_MON);
        clk_on <= true;
        settle;
        check_equal(n_loss, 2, "second loss");
        check_equal(n_wd, 3, "the watchdog ran without the core's clock");
        check_time(max_out, (3 * (WD + PULSE) + 100) * T_MON, "its time too");

      elsif run("chatter") then
        lock_a <= '1';
        settle;
        for i in 1 to 5 loop                -- 10 cycles apart: each one counts
          dip(10 * T_MON);
          wait for 10 * T_MON;
        end loop;
        settle;
        check_equal(n_loss, 5, "every drop counts");
        check_equal(n_core, 1, "one reset of the core");
        check_time(max_out, 10 * T_MON, "the longest single drop");

      elsif run("watchdog") then
        wait for (2 * (WD + PULSE) + 100) * T_MON;  -- the oscillator starts late
        lock_a <= '1';
        settle;
        check_equal(n_wd, 2, "resets before the first lock");
        check_equal(n_rst, 2 * PULSE, "each of the set length");
        check_equal(n_puls, 2, "pulses");
        check_equal(n_loss, 0, "no loss");
        dip((WD - 10) * T_MON);
        settle;
        check_equal(n_wd, 2, "none just before its time");
        dip((WD + 40) * T_MON);
        settle;
        check_equal(n_wd, 3, "one after it");

      elsif run("test_request") then
        lock_a <= '1';
        settle;
        request(1);
        wait for 20 * T_MON;
        check_equal(n_rst, 1, "one cycle");
        check_equal(n_test, 1, "tests");
        n0 := n_rst; p0 := n_puls;
        request(100);
        wait until pll_rst = '1' for 20 * T_MON;
        check_equal(pll_rst, '1', "the reset has started");
        lock_a <= '0';                      -- as the PLL does
        clk_on <= false;
        wait until pll_rst = '0' for 200 * T_MON;
        wait for 40 * T_MON;
        lock_a <= '1';
        clk_on <= true;
        settle;
        check_equal(n_rst - n0, 100, "its length");
        check_equal(n_puls - p0, 1, "one pulse");
        check_equal(n_test, 2, "tests");
        check_equal(n_loss, 1, "one loss");
        check_time(last_out, 140 * T_MON, "its time");
        check_equal(n_wd, 0, "no watchdog reset");
        -- longer than the watchdog's patience: both work
        request(700);
        wait until pll_rst = '1' for 20 * T_MON;
        lock_a <= '0';
        wait until pll_rst = '0' for 1000 * T_MON;
        lock_a <= '1';
        settle;
        check_equal(n_wd, 2, "watchdog resets during the test");
        check_equal(n_loss, 2, "still one loss each");
        check_equal(n_test, 3, "tests");
      end if;
    end loop;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 5 ms);
end architecture;
