-- Standalone spdif_tx test.  The testbench records the line level of every UI and
-- the samples it presented; a VUnit post_check (sim/tb/spdif/vunit_cfg.py) decodes
-- the stream with model/spdif.py and compares it bit for bit with model/spdif.encode.
--
-- In VHDL it checks: spdif_o only changes after a ui_tick clock, sample_req comes
-- every 128 ticks, and inputs are latched at sample_req (the testbench drives
-- garbage right after sample_req and the real next samples 63 UI later).
-- cs_bits changes in the middle of block 0; block 1 must carry the new value.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

library eq;
use eq.eq_pkg.all;
use eq.tb_spdif_pkg.all;

entity tb_spdif_tx is
  generic (
    runner_cfg  : string;
    output_path : string;
    sparse_tick : boolean := false;   -- ui_tick with irregular gaps instead of every clock
    n_frames    : natural := 400
  );
end entity;

architecture tb of tb_spdif_tx is
  constant CS2 : std_logic_vector(39 downto 0) := x"0F_ED_CB_A9_87";

  signal clk     : std_logic := '0';
  signal rst     : std_logic := '1';
  signal ui_tick : std_logic := '0';
  signal sa, sb  : sample_t := (others => '0');
  signal req     : std_logic;
  signal cs      : std_logic_vector(39 downto 0) := TB_CS;
  signal so      : std_logic;
  signal done    : boolean := false;
begin
  clk <= not clk after 5 ns;

  dut : entity eq.spdif_tx
    port map (clk => clk, rst => rst, ui_tick => ui_tick, sample_a => sa, sample_b => sb,
              sample_req => req, cs_bits => cs, spdif_o => so);

  p_tick : process (clk)
    variable lfsr : unsigned(15 downto 0) := x"ACE1";
    variable gap  : natural := 0;
  begin
    if rising_edge(clk) then
      if not sparse_tick then
        ui_tick <= '1';
      elsif gap = 0 then
        ui_tick <= '1';
        lfsr := lfsr(14 downto 0) & (lfsr(15) xor lfsr(13) xor lfsr(12) xor lfsr(10));
        gap  := to_integer(lfsr(1 downto 0)) + 1;   -- 1..4 idle clocks
      else
        ui_tick <= '0';
        gap := gap - 1;
      end if;
    end if;
  end process;

  -- Sample source + recorder
  p_rec : process (clk)
    file f_lv, f_sm : text;
    variable opened  : boolean := false;
    variable lv      : line;
    variable ls      : line;
    variable n       : integer := -1;   -- frame latched at the last sample_req
    variable ticks   : natural := 0;    -- ticks since the last sample_req
    variable ui_seen : natural := 0;
    variable prev_tick : std_logic := '0';
    variable prev_so : std_logic := '0';
    variable first   : boolean := true;
  begin
    if rising_edge(clk) then
      if not opened then
        file_open(f_lv, output_path & "tx_levels.txt", write_mode);
        file_open(f_sm, output_path & "tx_samples.txt", write_mode);
        opened := true;
      end if;
      if rst = '1' then
        sa <= gen_sample(0, 0);
        sb <= gen_sample(0, 1);
      elsif not done then
        -- registered output: changes only after a ui_tick clock
        if prev_tick = '0' and so /= prev_so then
          error("spdif_o changed without ui_tick");
        end if;
        if prev_tick = '1' then
          -- level of the UI emitted at the previous edge
          if so = '1' then write(lv, character'('1')); else write(lv, character'('0')); end if;
          ui_seen := ui_seen + 1;
          if ui_seen mod 128 = 0 then
            writeline(f_lv, lv);
          end if;
        end if;
        if req = '1' then
          if n >= 0 then
            check_equal(ticks, 128, "ticks between sample_req");
          end if;
          check(prev_tick = '1', "sample_req not on a ui_tick clock");
          n := n + 1;
          write(ls, integer'image(to_integer(sa)) & " " & integer'image(to_integer(sb)));
          writeline(f_sm, ls);
          ticks := 0;
          sa <= x"DEAD00" + n;            -- garbage until 63 UI later
          sb <= x"BEEF00" - n;
          if n = 100 then
            cs <= CS2;
          end if;
          if n = n_frames then
            done <= true;
          end if;
        end if;
        if ui_tick = '1' then
          ticks := ticks + 1;
          if ticks = 63 then
            sa <= gen_sample(n + 1, 0);
            sb <= gen_sample(n + 1, 1);
          end if;
        end if;
      end if;
      if rst = '0' then prev_tick := ui_tick; else prev_tick := '0'; end if;
      prev_so   := so;
    end if;
  end process;

  main : process
  begin
    test_runner_setup(runner, runner_cfg);
    while test_suite loop
      if run("encode") then
        rst <= '1';
        wait for 50 ns;
        wait until rising_edge(clk);
        rst <= '0';
        wait until done;
        wait for 100 ns;
        info("recorded " & integer'image(n_frames) & " frames; Python post_check decodes them");
      end if;
    end loop;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 100 ms);
end architecture;
