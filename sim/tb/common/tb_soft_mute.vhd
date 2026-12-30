-- soft_mute against a model of its spec: random samples, settings at any time (also in the
-- middle of a fade), every fade code; full gain bit for bit, silence exact; muted after
-- configuration and after a reset at any time, until the first setting.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;

entity tb_soft_mute is
  generic (runner_cfg : string);
end entity;

architecture sim of tb_soft_mute is
  constant T    : time := 10 ns;
  constant LAT  : natural := 6;
  signal clk    : std_logic := '0';
  signal rst    : std_logic := '0';
  signal set    : std_logic := '0';
  signal data   : std_logic_vector(31 downto 0) := (others => '0');
  signal in_v   : std_logic := '0';
  signal in_a, in_b, out_a, out_b : sample_t := (others => '0');
  signal out_v, st_mute, st_fade, st_rst : std_logic;
begin
  clk <= not clk after T / 2;

  dut : entity work.soft_mute
    port map (
      clk => clk, rst => rst, set => set, data => data, in_valid => in_v, in_a => in_a,
      in_b => in_b, out_valid => out_v, out_a => out_a, out_b => out_b, st_mute => st_mute,
      st_fade => st_fade, st_rst => st_rst);

  p_main : process
    variable s1, s2 : positive := 7;
    variable g      : natural := 0;           -- the model's gain
    variable muted  : boolean := true;
    variable step   : positive := 65536;
    variable n_full, n_zero, n_part, n_turn : natural := 0;

    impure function rnd(k : positive) return natural is     -- 0 .. k - 1
      variable r : real;
    begin
      uniform(s1, s2, r);
      return integer(floor(r * real(k)));
    end function;

    impure function rnd_sample return sample_t is
    begin
      case rnd(8) is
        when 0      => return to_signed(2 ** 23 - 1, SAMPLE_W);
        when 1      => return to_signed(-2 ** 23, SAMPLE_W);
        when 2      => return to_signed(rnd(3) - 1, SAMPLE_W);
        when others => return to_signed(rnd(2 ** 24) - 2 ** 23, SAMPLE_W);
      end case;
    end function;

    function expected(x : sample_t; gain : natural) return sample_t is
      variable p : signed(47 downto 0);
    begin
      p := resize(x * to_signed(gain, 18), 48) + 32768;
      return resize(shift_right(p, 16), SAMPLE_W);
    end function;

    procedure tick is
    begin
      wait until rising_edge(clk);
      wait for 1 ns;
    end procedure;

    procedure setting(m : boolean; code : natural) is
    begin
      if g /= 0 and g /= 65536 then n_turn := n_turn + 1; end if;
      data    <= std_logic_vector(to_unsigned(rnd(2 ** 20), 32));       -- the other bits: ignored
      data(0) <= '1' when m else '0';
      data(7 downto 4) <= std_logic_vector(to_unsigned(code, 4));
      set     <= '1';
      tick;
      set     <= '0';
      data    <= (others => '1');
      muted := m;
      step  := 65536 / 2 ** code;
      check_equal(st_mute, m, "st_mute");
      check_equal(st_rst, '0', "st_rst after a setting");
    end procedure;

    procedure sample is
      variable a, b : sample_t;
    begin
      a := rnd_sample;
      b := rnd_sample;
      if muted then g := maximum(g - step, 0); else g := minimum(g + step, 65536); end if;
      in_a <= a;
      in_b <= b;
      in_v <= '1';
      tick;
      in_v <= '0';
      in_a <= rnd_sample;                     -- they need not hold
      in_b <= rnd_sample;
      check_equal(st_fade, (muted and g /= 0) or (not muted and g /= 65536), "st_fade");
      for i in 2 to LAT loop
        check_equal(out_v, '0', "out_valid too early");
        tick;
      end loop;
      check_equal(out_v, '1', "out_valid");
      check_equal(out_a, expected(a, g), "out_a");
      check_equal(out_b, expected(b, g), "out_b");
      if g = 65536 then
        check(out_a = a and out_b = b, "full gain: bit for bit");
        n_full := n_full + 1;
      elsif g = 0 then
        check(out_a = 0 and out_b = 0, "muted: zero");
        n_zero := n_zero + 1;
      else
        n_part := n_part + 1;
      end if;
      for i in 0 to rnd(6) + 2 loop
        tick;
        check_equal(out_v, '0', "one strobe per sample");
        check(out_a = expected(a, g) and out_b = expected(b, g), "the output holds");
      end loop;
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    while test_suite loop
      if run("random") then
        check_equal(st_mute, '1', "muted after configuration");
        check_equal(st_rst, '1', "by the reset");
        for i in 1 to 20 loop
          sample;
        end loop;
        check_equal(n_zero, 20, "silent until the first setting");
        for k in 1 to 400 loop
          for i in 0 to rnd(120) loop
            sample;
          end loop;
          setting(rnd(2) = 0, rnd(9));
        end loop;
        check(n_full > 1000 and n_zero > 1000 and n_part > 1000 and n_turn > 20, "coverage: "
              & integer'image(n_full) & " " & integer'image(n_zero) & " "
              & integer'image(n_part) & " " & integer'image(n_turn));
      elsif run("codes") then                 -- the way takes 2^code samples
        setting(false, 0);
        sample;
        for code in 0 to 15 loop
          for m in 1 downto 0 loop
            setting(m = 1, code);
            for i in 1 to 2 ** code loop
              if i <= 40 or i > 2 ** code - 40 then
                check_equal(st_fade, '1', "the fade runs, code " & integer'image(code));
              end if;
              sample;
            end loop;
            check_equal(st_fade, '0', "the fade is over, code " & integer'image(code));
          end loop;
        end loop;
      elsif run("reset") then
        for k in 0 to 7 loop                  -- while it plays, in a fade up or down, while muted
          setting(false, 0);
          sample;
          setting(k mod 2 = 1, 4);
          for i in 1 to 3 * k loop
            sample;
          end loop;
          in_v <= '1';                        -- a sample on its way is dropped
          tick;
          in_v <= '0';
          rst  <= '1';
          for i in 1 to 10 loop
            tick;
            check(out_v = '0' and out_a = 0 and out_b = 0, "output cleared by rst");
          end loop;
          rst   <= '0';
          muted := true;
          g     := 0;
          check_equal(st_mute, '1', "muted by rst");
          check_equal(st_rst, '1', "st_rst");
          n_zero := 0;
          for i in 1 to 20 loop
            sample;
          end loop;
          check_equal(n_zero, 20, "silent from the first sample on");
          check_equal(st_rst, '1', "st_rst stays");
          setting(k mod 4 < 2, 0);            -- the first setting, also "on", ends it
        end loop;
      end if;
    end loop;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 200 ms);
end architecture;
