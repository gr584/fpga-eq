-- Bit-exact replay of a model vector file through the Cmod A7's IIR EQ engine (eq_iir).
--
-- File (written by model.eq_fir.write_vectors in the VUnit pre_config, see
-- vunit_cfg.py), one operation per line, decimal integers; a 48-bit word is given as
-- hi (bits 47..32, signed) and lo (bits 31..0 as a signed 32-bit integer):
--   0 addr hi lo                coefficient write while the engine is idle
--   1 addr hi lo                coefficient write during the next sample's computation
--                               (at a random clock while busy)
--   2 (hi lo) x 4  dry x 4  ya yb bank tap chg sn so
--                               sample: in_valid, in_n0 and in_dry of the four streams;
--                               expect out_a = ya, out_b = yb, sat_node = sn, sat_out = so
--                               at out_valid, and cur_bank = bank, cur_tap = tap, sw_busy =
--                               chg after the in_valid clock
--   3                           reset: rst for 2 clocks; clears `committed`
--   4 sw tap clr keep stay warm fade late ok   change request: sw_req with sw_bank = sw, sw_tap =
--                               tap, ... at a random clock in the idle gap before the
--                               next sample, or (late = 1) on the clock of its in_valid.
--                               ok = 0: the engine is busy and must ignore it (sw_busy =
--                               '1' on that clock)
--   5 sw tap clr keep stay warm fade ok   the same, at a random clock during the computation of
--                               the sample on the line before (still before the next
--                               in_valid)
--   6 bank c                    committed(bank) = c, while the engine is idle
--
-- Per sample the testbench also checks: out_valid comes exactly LAT = 20N + 27 clocks
-- after in_valid; busy is '1' from the clock after in_valid up to the clock before
-- out_valid; in_n0 and in_dry are needed only on the 8 clocks after in_valid (they are
-- inverted later); G_POKE: in_valid pulses while busy are ignored; out_valid and
-- the sat_* never pulse at any other time. Between samples the engine idles 0..G_GAP clocks (random).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;
use work.eq_fir_pkg.all;

entity tb_eq_iir is
  generic (
    runner_cfg   : string;
    output_path  : string;
    G_FILE       : string    := "eq_vectors.txt";
    G_STAGE_LOG2 : positive  := 5;
    G_GAP        : natural   := 20;     -- max idle clocks between samples
    G_POKE       : boolean   := true;   -- pulse in_valid while busy (must be ignored)
    G_SEED       : positive  := 1
  );
end entity;

architecture tb of tb_eq_iir is
  constant N   : natural := 2**G_STAGE_LOG2;
  constant LAT : natural := 20 * N + 27;

  signal clk       : std_logic := '0';
  signal rst       : std_logic := '1';
  signal in_valid  : std_logic := '0';
  signal in_n0     : node_arr_t := (others => (others => '0'));
  signal in_dry    : fir_dly_arr_t := (others => (others => '0'));
  signal committed : std_logic_vector(1 downto 0) := "00";
  signal sat_node, sat_out : std_logic;
  signal sw_req    : std_logic := '0';
  signal sw_bank   : std_logic := '0';
  signal sw_tap    : tap_t := TAP_DRY;
  signal sw_clear  : std_logic := '0';
  signal sw_keep   : std_logic := '0';
  signal sw_stay   : std_logic := '0';
  signal sw_warm   : unsigned(15 downto 0) := (others => '0');
  signal sw_fade   : unsigned(3 downto 0) := (others => '0');
  signal sw_busy   : std_logic;
  signal cur_bank  : std_logic;
  signal cur_tap   : tap_t;
  signal cw_en     : std_logic := '0';
  signal cw_addr   : unsigned(G_STAGE_LOG2 + 4 downto 0) := (others => '0');
  signal cw_data   : std_logic_vector(47 downto 0) := (others => '0');
  signal busy      : std_logic;
  signal out_valid : std_logic;
  signal out_a     : sample_t;
  signal out_b     : sample_t;

  signal done      : boolean := false;
  signal n_ovld    : natural := 0;
begin
  clk <= not clk after 5 ns when not done;

  dut : entity work.eq_iir
    generic map (G_STAGE_LOG2 => G_STAGE_LOG2)
    port map (
      clk => clk, rst => rst, in_valid => in_valid, in_n0 => in_n0, in_dry => in_dry,
      committed => committed,
      sw_req => sw_req, sw_bank => sw_bank, sw_tap => sw_tap, sw_clear => sw_clear,
      sw_keep => sw_keep, sw_stay => sw_stay,
      sw_warm => sw_warm, sw_fade => sw_fade, sw_busy => sw_busy, cur_bank => cur_bank,
      cur_tap => cur_tap, cw_en => cw_en, cw_addr => cw_addr, cw_data => cw_data,
      busy => busy, out_valid => out_valid, out_a => out_a, out_b => out_b,
      sat_node => sat_node, sat_out => sat_out);

  p_mon : process (clk)
  begin
    if rising_edge(clk) then
      if out_valid = '1' then
        n_ovld <= n_ovld + 1;
      else
        check(sat_node = '0' and sat_out = '0', "sat_node or sat_out without out_valid");
      end if;
    end if;
  end process;

  p_main : process
    file f          : text;
    variable l      : line;
    variable nl     : line;                -- look-ahead line (op 5 after a sample)
    variable have_nl : boolean := false;
    variable op     : integer;
    variable a, b   : integer;
    variable dry    : integer_vector(0 to 3);
    variable ya, yb : integer;
    variable ebk, etp, ech, esn, eso : integer;
    variable addr, hi, lo : integer;
    variable s1, s2 : positive := G_SEED;
    variable rnd    : real;
    variable n_smp  : natural := 0;
    variable n_err  : natural := 0;
    variable t      : natural;
    variable t_wr   : natural;
    variable t_pk   : natural;
    variable t_rq   : natural;
    -- a pending write (op 1), a request for the computation (look-ahead), a late one
    variable wb_p   : boolean := false;
    variable wb_a   : integer := 0;
    variable wb_d   : std_logic_vector(47 downto 0);
    variable rq_p   : boolean := false;    -- issue during the next sample's computation
    variable lt_p   : boolean := false;    -- issue on the next in_valid clock
    variable rq     : integer_vector(0 to 8);    -- a request in the gap
    variable rq_l   : integer_vector(0 to 8);    -- the late one (next in_valid)
    variable rq_d   : integer_vector(0 to 8);    -- the one during the sample
    variable n_pk, n_wb, n_rq, n_rqc, n_lt, n_ign : natural := 0;

    impure function urand(n : positive) return natural is   -- 0 .. n-1
    begin
      uniform(s1, s2, rnd);
      return integer(floor(rnd * real(n))) mod n;
    end function;

    procedure tick is
    begin
      wait until rising_edge(clk);
    end procedure;

    function word48(h, w : integer) return std_logic_vector is
    begin
      return std_logic_vector(to_signed(h, 16)) & std_logic_vector(to_signed(w, 32));
    end function;

    procedure read_req(variable ln : inout line; variable r : out integer_vector) is
      variable v : integer;
    begin
      for i in 0 to 8 loop
        read(ln, v);
        r(i) := v;
      end loop;
    end procedure;

    -- drive sw_* for request r on this clock (sw_req = '1'); the expected verdict r(8)
    procedure drive_req(r : integer_vector) is
    begin
      sw_req   <= '1';
      sw_bank  <= '1' when r(0) = 1 else '0';
      sw_tap   <= std_logic_vector(to_unsigned(r(1), 2));
      sw_clear <= '1' when r(2) = 1 else '0';
      sw_keep  <= '1' when r(3) = 1 else '0';
      sw_stay  <= '1' when r(4) = 1 else '0';
      sw_warm  <= to_unsigned(r(5), 16);
      sw_fade  <= to_unsigned(r(6), 4);
    end procedure;

    procedure check_take(r : integer_vector; msg : string) is
    begin
      -- on the sw_req clock: the engine takes it unless it is busy
      check_equal(sw_busy, r(8) = 0, msg & ": sw_busy on the request clock");
      if r(8) = 0 then
        n_ign := n_ign + 1;
      end if;
    end procedure;

    procedure end_req is
    begin
      sw_req   <= '0';
      sw_bank  <= not sw_bank;                  -- only sampled with sw_req
      sw_tap   <= not sw_tap;
      sw_clear <= not sw_clear;
      sw_keep  <= not sw_keep;
      sw_stay  <= not sw_stay;
      sw_warm  <= not sw_warm;
      sw_fade  <= sw_fade + 5;
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    file_open(f, output_path & G_FILE, read_mode);
    tick; tick;
    rst <= '0';
    tick;

    loop
      if have_nl then
        l := nl;
        have_nl := false;
      else
        exit when endfile(f);
        readline(f, l);
      end if;
      read(l, op);
      case op is
        when 0 =>
          read(l, addr); read(l, hi); read(l, lo);
          cw_en   <= '1';
          cw_addr <= to_unsigned(addr, cw_addr'length);
          cw_data <= word48(hi, lo);
          tick;
          cw_en <= '0';

        when 1 =>
          read(l, addr); read(l, hi); read(l, lo);
          check(not wb_p, "two pending writes in a row (file error)");
          wb_p := true;
          wb_a := addr;
          wb_d := word48(hi, lo);

        when 4 =>
          read_req(l, rq);
          if rq(7) = 1 then
            lt_p := true;                          -- with the next in_valid
            rq_l := rq;
          else
            -- now, in the idle gap, at a random clock
            for i in 1 to urand(4) loop
              tick;
            end loop;
            drive_req(rq);
            check_take(rq, "request (gap)");
            tick;
            end_req;
            n_rq := n_rq + 1;
          end if;

        when 2 =>
          for i in 0 to 3 loop
            read(l, hi); read(l, lo);
            in_n0(i) <= signed(word48(hi, lo));
          end loop;
          for i in 0 to 3 loop
            read(l, dry(i));
          end loop;
          read(l, ya); read(l, yb);
          read(l, ebk); read(l, etp); read(l, ech); read(l, esn); read(l, eso);
          -- look ahead: op 5 on the next line goes in during this sample's computation
          if not endfile(f) then
            readline(f, nl);
            have_nl := true;
            if nl'length > 0 and nl.all(nl'low) = '5' then
              read(nl, op);
              for i in 0 to 6 loop
                read(nl, rq_d(i));
              end loop;
              rq_d(7) := 0;
              read(nl, rq_d(8));
              rq_p    := true;
              have_nl := false;
            end if;
          end if;

          check_equal(busy, '0', "busy before a sample");
          for i in 0 to 3 loop
            in_dry(i) <= to_signed(dry(i), SAMPLE_W);
          end loop;
          in_valid <= '1';
          if lt_p then
            drive_req(rq_l);
            check_take(rq_l, "request (on the in_valid clock of sample "
                             & integer'image(n_smp) & ")");
            n_lt := n_lt + 1;
          end if;
          t_wr := 2 + urand(LAT - 3);       -- clocks of the pending write, poke, request
          t_pk := 1 + urand(LAT - 2);
          t_rq := 2 + urand(LAT - 3);
          tick;
          if lt_p then
            end_req;
            lt_p := false;
          end if;
          in_valid <= '0';
          t := 1;
          loop
            if t = 9 then
              for i in 0 to 3 loop
                in_n0(i)  <= not in_n0(i);
                in_dry(i) <= not in_dry(i);
              end loop;
            end if;
            if t = 2 then                    -- the values registered at in_valid
              check_equal(cur_bank, ebk = 1, "cur_bank, sample " & integer'image(n_smp));
              check_equal(to_integer(unsigned(cur_tap)), etp, "cur_tap, sample " & integer'image(n_smp));
              check_equal(sw_busy, ech = 1, "sw_busy, sample " & integer'image(n_smp));
            end if;
            if wb_p and t = t_wr then
              cw_en   <= '1';
              cw_addr <= to_unsigned(wb_a, cw_addr'length);
              cw_data <= wb_d;
              n_wb    := n_wb + 1;
            end if;
            if rq_p and t = t_rq then
              drive_req(rq_d);
              check_take(rq_d, "request (during sample " & integer'image(n_smp) & ")");
              n_rqc := n_rqc + 1;
            end if;
            if G_POKE and t = t_pk and urand(4) = 0 then
              in_valid <= '1';
              n_pk := n_pk + 1;
            end if;
            tick;
            cw_en    <= '0';
            in_valid <= '0';
            if rq_p and t = t_rq then
              end_req;
              rq_p := false;
            end if;
            if t < LAT then
              check_equal(busy, '1', "busy during the computation, clock " & integer'image(t));
              check_equal(out_valid, '0', "early out_valid, clock " & integer'image(t));
            end if;
            exit when t = LAT;
            t := t + 1;
          end loop;
          wb_p := false;
          check_equal(out_valid, '1', "out_valid " & integer'image(LAT) & " clocks after in_valid");
          check_equal(busy, '0', "busy at out_valid");
          check_equal(sat_node, esn = 1, "sat_node, sample " & integer'image(n_smp));
          check_equal(sat_out, eso = 1, "sat_out, sample " & integer'image(n_smp));
          if out_a /= to_signed(ya, SAMPLE_W) or out_b /= to_signed(yb, SAMPLE_W) then
            n_err := n_err + 1;
            if n_err <= 10 then
              error("sample " & integer'image(n_smp) & ": got " &
                    integer'image(to_integer(out_a)) & " " & integer'image(to_integer(out_b)) &
                    ", expected " & integer'image(ya) & " " & integer'image(yb));
            end if;
          end if;
          n_smp := n_smp + 1;
          for i in 1 to urand(G_GAP + 1) loop
            tick;
          end loop;

        when 3 =>
          rst <= '1';
          committed <= "00";
          tick; tick;
          rst <= '0';
          tick;

        when 6 =>
          read(l, a); read(l, b);
          committed(a) <= '1' when b = 1 else '0';
          tick;

        when others =>
          failure("bad op " & integer'image(op));
      end case;
    end loop;
    file_close(f);
    tick;
    check_equal(n_ovld, n_smp, "out_valid pulses = samples");
    check_equal(n_err, 0, "samples that differ from the model");
    info(integer'image(n_smp) & " samples, " & integer'image(n_wb) & " writes while busy, " &
         integer'image(n_rq) & " requests in a gap, " & integer'image(n_rqc) &
         " during a sample, " & integer'image(n_lt) & " on an in_valid clock (" &
         integer'image(n_ign) & " ignored), " & integer'image(n_pk) & " ignored in_valid pulses");
    done <= true;
    test_runner_cleanup(runner);
  end process;
end architecture;
