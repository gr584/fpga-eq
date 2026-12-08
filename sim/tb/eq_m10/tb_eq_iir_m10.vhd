-- Bit-exact replay of a model vector file through the MAX1000's IIR EQ engine (eq_iir_m10).
--
-- File (written by model.eq_iir_m10.write_vectors in the VUnit pre_config, see
-- vunit_cfg.py), one operation per line, decimal integers:
--   0 <addr> <word>                     coefficient write while the engine is idle
--   1 <addr> <word>                     coefficient write during the next sample's
--                                       computation (at a random clock while busy;
--                                       always to the bank that sample does not use)
--   2 <a> <b> <bank> <byp> <clr> <ya> <yb>
--                                       sample: in_valid with in_a = a, in_b = b and the
--                                       bank / bypass / clear inputs; expect out_a = ya,
--                                       out_b = yb at out_valid
--   3                                   reset: rst for 2 clocks
--
-- Per sample the testbench also checks:
--   * out_valid comes exactly LAT = (2N + 4) * 11 + 1 clocks after in_valid, busy is '1'
--     from the clock after in_valid up to out_valid;
--   * in_a / in_b are only needed for 14 clocks: after that they are set to other values;
--   * G_POKE: in_valid pulses while busy (with other inputs) are ignored;
--   * out_valid never pulses at any other time (monitor).
-- Between samples the engine idles 0..G_GAP clocks (random).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;

entity tb_eq_iir_m10 is
  generic (
    runner_cfg   : string;
    output_path  : string;
    G_FILE       : string   := "eq_vectors.txt";
    G_STAGE_LOG2 : positive := 4;
    G_GAP        : natural  := 20;      -- max idle clocks between samples
    G_POKE       : boolean  := true;    -- pulse in_valid while busy (must be ignored)
    G_SEED       : positive := 1
  );
end entity;

architecture tb of tb_eq_iir_m10 is
  constant N      : natural := 2**G_STAGE_LOG2;
  constant OP_LEN : natural := 11;
  constant HOLD   : natural := OP_LEN + 3;  -- clocks in_a / in_b must hold after in_valid

  signal clk       : std_logic := '0';
  signal rst       : std_logic := '1';
  signal in_valid  : std_logic := '0';
  signal in_a      : sample_t := (others => '0');
  signal in_b      : sample_t := (others => '0');
  signal bank      : std_logic := '0';
  signal bypass    : std_logic := '0';
  signal clear     : std_logic := '0';
  signal cw_en     : std_logic := '0';
  signal cw_addr   : unsigned(G_STAGE_LOG2 + 4 downto 0) := (others => '0');
  signal cw_data   : std_logic_vector(31 downto 0) := (others => '0');
  signal busy      : std_logic;
  signal out_valid : std_logic;
  signal out_a     : sample_t;
  signal out_b     : sample_t;

  signal done      : boolean := false;
  signal n_ovld    : natural := 0;       -- out_valid pulses seen (monitor)
begin
  clk <= not clk after 5 ns when not done;

  dut : entity work.eq_iir_m10
    generic map (G_STAGE_LOG2 => G_STAGE_LOG2)
    port map (
      clk => clk, rst => rst, in_valid => in_valid, in_a => in_a, in_b => in_b,
      bank => bank, bypass => bypass, clear => clear, cw_en => cw_en, cw_addr => cw_addr,
      cw_data => cw_data, busy => busy, out_valid => out_valid, out_a => out_a,
      out_b => out_b);

  p_mon : process (clk)
  begin
    if rising_edge(clk) then
      if out_valid = '1' then
        n_ovld <= n_ovld + 1;
      end if;
    end if;
  end process;

  p_main : process
    file f         : text;
    variable l     : line;
    variable op    : integer;
    variable a, b  : integer;
    variable bk, bp: integer;
    variable cl    : integer;
    variable ya, yb: integer;
    variable addr  : integer;
    variable word  : integer;
    variable s1, s2: positive := G_SEED;
    variable rnd   : real;
    variable n_smp : natural := 0;
    variable n_err : natural := 0;
    variable lat   : natural;
    variable t     : natural;
    variable t_wr  : natural;
    variable t_pk  : natural;
    variable pend  : boolean := false;
    variable p_adr : integer := 0;
    variable p_wrd : integer := 0;
    variable n_pk  : natural := 0;
    variable n_wb  : natural := 0;

    impure function urand(n : positive) return natural is   -- 0 .. n-1
    begin
      uniform(s1, s2, rnd);
      return integer(floor(rnd * real(n))) mod n;
    end function;

    procedure tick is
    begin
      wait until rising_edge(clk);
    end procedure;

    procedure write_word(ad : integer; wd : integer) is
    begin
      cw_en   <= '1';
      cw_addr <= to_unsigned(ad, cw_addr'length);
      cw_data <= std_logic_vector(to_signed(wd, 32));
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    file_open(f, output_path & G_FILE, read_mode);
    tick; tick;
    rst <= '0';
    tick;

    while not endfile(f) loop
      readline(f, l);
      read(l, op);
      case op is
        when 0 =>
          read(l, addr); read(l, word);
          write_word(addr, word);
          tick;
          cw_en <= '0';

        when 1 =>
          read(l, addr); read(l, word);
          check(not pend, "two pending writes in a row (file error)");
          pend  := true;
          p_adr := addr;
          p_wrd := word;

        when 2 =>
          read(l, a); read(l, b); read(l, bk); read(l, bp); read(l, cl); read(l, ya); read(l, yb);
          lat := (2 * N + 4) * OP_LEN + 1;
          check_equal(busy, '0', "busy before a sample");
          in_a     <= to_signed(a, SAMPLE_W);
          in_b     <= to_signed(b, SAMPLE_W);
          if bk = 1 then bank <= '1'; else bank <= '0'; end if;
          if bp = 1 then bypass <= '1'; else bypass <= '0'; end if;
          if cl = 1 then clear <= '1'; else clear <= '0'; end if;
          in_valid <= '1';
          t_wr := 1 + urand(lat - 2);       -- clock of the pending write (1 .. lat-2)
          t_pk := 1 + urand(lat - 2);       -- clock of the ignored in_valid
          tick;
          in_valid <= '0';
          -- scramble bank / bypass / clear at once (they are sampled with in_valid)
          bank   <= not bank;
          bypass <= not bypass;
          clear  <= not clear;
          t := 1;
          loop
            if t = HOLD + 1 then             -- inputs no longer needed
              in_a <= not in_a;
              in_b <= in_b + 12345;
            end if;
            if pend and t = t_wr then
              write_word(p_adr, p_wrd);
              n_wb := n_wb + 1;
            end if;
            if G_POKE and t = t_pk and urand(4) = 0 then
              in_valid <= '1';
              n_pk := n_pk + 1;
            end if;
            tick;
            cw_en    <= '0';
            in_valid <= '0';
            if t < lat then
              check_equal(busy, '1', "busy during the computation, clock " & integer'image(t));
              check_equal(out_valid, '0', "early out_valid, clock " & integer'image(t));
            end if;
            exit when t = lat;
            t := t + 1;
          end loop;
          pend := false;
          check_equal(out_valid, '1', "out_valid " & integer'image(lat) & " clocks after in_valid");
          if out_a /= to_signed(ya, SAMPLE_W) or out_b /= to_signed(yb, SAMPLE_W) then
            n_err := n_err + 1;
            if n_err <= 10 then
              error("sample " & integer'image(n_smp) & ": got " &
                    integer'image(to_integer(out_a)) & " " & integer'image(to_integer(out_b)) &
                    ", expected " & integer'image(ya) & " " & integer'image(yb));
            end if;
          end if;
          n_smp := n_smp + 1;
          tick;
          check_equal(busy, '0', "busy after out_valid");
          for i in 1 to urand(G_GAP + 1) loop
            tick;
          end loop;

        when 3 =>
          rst <= '1';
          tick; tick;
          rst <= '0';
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
         integer'image(n_pk) & " ignored in_valid pulses");
    done <= true;
    test_runner_cleanup(runner);
  end process;
end architecture;
