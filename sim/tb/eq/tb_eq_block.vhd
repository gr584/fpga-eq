-- Testbench of the EQ chain rtl/eq/eq_block.vhd (eq_ctl, eq_fir, eq_iir): commands, status
-- and audio against the model (`Chain` in model/eq_fir.py; the script comes from
-- vunit_cfg.py). Every operation has its exact clock, so commands meet samples at any phase:
-- a line is "dt op ...", dt = clocks since the line before (0: the same clock); 32-bit
-- values as signed integers.
--
--   s a b ya yb sn so        a sample (op 0): in_valid with in_a = a, in_b = b; eq_lat()
--                            clocks later expect out_valid with out_a = ya, out_b = yb,
--                            sat_node = sn, sat_out = so
--   c data ok                a command (op 1 'A', 2 'D', 3 'X', 4 'Y', 5 'H', 6 'J', 7 'Z', 8 'V');
--                            ok = the verdict expected on the next clock
--   status (op 10)           bank tap src d_a d_b change open crc0 crc1 commits fopen fbank
--                            fvalid fcrc0 fcrc1 seals: check the status in this clock (fbank
--                            only while fopen)
--   reset (op 9)             rst for this clock; samples still in work give no output
--
-- Also checked on every clock: out_valid, sat_node and sat_out come at no other time, ok and
-- bad only after a command, busy is '0' when a command comes; data is scrambled while no
-- word is in work.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

use work.eq_pkg.all;
use work.eq_fir_pkg.all;

entity tb_eq_block is
  generic (
    runner_cfg     : string;
    output_path    : string;
    G_FILE         : string   := "block_vectors.txt";
    G_STAGE_LOG2   : positive := 1;
    G_FIR_SEG_LOG2 : positive := 5;
    G_FIR_SEGS     : positive := 2;
    G_FIR_D        : natural  := 20
  );
end entity;

architecture tb of tb_eq_block is
  constant LAT : natural := eq_lat(G_STAGE_LOG2, G_FIR_SEG_LOG2);

  signal clk       : std_logic := '0';
  signal rst       : std_logic := '1';
  signal cmd       : std_logic_vector(1 to 8) := (others => '0');
  signal data      : std_logic_vector(31 downto 0) := (others => '0');
  signal busy, ok, bad : std_logic;
  signal in_valid  : std_logic := '0';
  signal in_a      : sample_t := (others => '0');
  signal in_b      : sample_t := (others => '0');
  signal out_valid : std_logic;
  signal out_a     : sample_t;
  signal out_b     : sample_t;
  signal sat_node, sat_out : std_logic;
  signal st        : eq_status_t;
  signal done      : boolean := false;
begin
  clk <= not clk after 5 ns when not done;

  dut : entity work.eq_block
    generic map (
      G_STAGE_LOG2 => G_STAGE_LOG2, G_FIR_SEG_LOG2 => G_FIR_SEG_LOG2,
      G_FIR_SEGS => G_FIR_SEGS, G_FIR_D => G_FIR_D)
    port map (
      clk => clk, rst => rst, start => cmd(1), word => cmd(2), commit => cmd(3),
      set_tap => cmd(4), f_open => cmd(5), f_word => cmd(6), f_seal => cmd(7), switch => cmd(8),
      data => data, busy => busy, ok => ok, bad => bad,
      in_valid => in_valid, in_a => in_a, in_b => in_b, out_valid => out_valid,
      out_a => out_a, out_b => out_b, sat_node => sat_node, sat_out => sat_out, st => st);

  p_main : process
    file f        : text;
    variable l    : line;
    variable dt, op, v, w : integer;
    variable now_c : natural := 0;                        -- this clock
    -- expected outputs in order
    type exp_t is record
      due, ya, yb, sn, so : integer;
    end record;
    type exp_arr_t is array (0 to 7) of exp_t;
    variable ex   : exp_arr_t;
    variable n_ex : natural := 0;
    -- expected verdict of the command in the last clock: -1 none
    variable vd, vd_q : integer := -1;
    -- status check in this clock
    variable stv  : integer_vector(0 to 15);
    variable st_p : boolean := false;
    variable n_cmd, n_smp, n_err, n_bad, n_st, n_rst : natural := 0;

    procedure fail(msg : string) is
    begin
      n_err := n_err + 1;
      if n_err <= 10 then
        error("clock " & integer'image(now_c) & ", sample " & integer'image(n_smp)
              & ", command " & integer'image(n_cmd) & ": " & msg);
      end if;
    end procedure;

    function s32(i : integer) return std_logic_vector is
    begin
      return std_logic_vector(to_signed(i, 32));
    end function;

    procedure check_status is
      procedure c(name : string; good : boolean) is
      begin
        if not good then
          fail("status " & name);
        end if;
      end procedure;
    begin
      c("bank", (st.bank = '1') = (stv(0) = 1));
      c("tap", to_integer(unsigned(st.tap)) = stv(1));
      c("src", to_integer(unsigned(st.src)) = stv(2));
      c("d_a", to_integer(st.d_a) = stv(3));
      c("d_b", to_integer(st.d_b) = stv(4));
      c("change", (st.change = '1') = (stv(5) = 1));
      c("open", (st.opn = '1') = (stv(6) = 1));
      c("crc0", st.crc0 = s32(stv(7)));
      c("crc1", st.crc1 = s32(stv(8)));
      c("commits", st.commits = stv(9));
      c("fopen", (st.fopen = '1') = (stv(10) = 1));
      c("fbank", stv(10) = 0 or (st.fbank = '1') = (stv(11) = 1));
      c("fvalid", to_integer(unsigned(st.fvalid)) = stv(12));
      c("fcrc0", st.fcrc0 = s32(stv(13)));
      c("fcrc1", st.fcrc1 = s32(stv(14)));
      c("seals", st.seals = stv(15));
      n_st := n_st + 1;
      st_p := false;
    end procedure;

    -- the end of this clock: check its outputs, then the next clock begins
    procedure tick is
    begin
      wait until rising_edge(clk);
      if n_ex > 0 and ex(0).due = now_c then
        if out_valid /= '1' then
          fail("no out_valid");
        elsif out_a /= to_signed(ex(0).ya, SAMPLE_W) or out_b /= to_signed(ex(0).yb, SAMPLE_W) then
          fail("got " & integer'image(to_integer(out_a)) & " " & integer'image(to_integer(out_b))
               & ", expected " & integer'image(ex(0).ya) & " " & integer'image(ex(0).yb));
        end if;
        if (sat_node = '1') /= (ex(0).sn = 1) or (sat_out = '1') /= (ex(0).so = 1) then
          fail("sat_node or sat_out");
        end if;
        ex(0 to 6) := ex(1 to 7);
        n_ex  := n_ex - 1;
        n_smp := n_smp + 1;
      elsif out_valid /= '0' or sat_node /= '0' or sat_out /= '0' then
        fail("out_valid, sat_node or sat_out without a sample");
      end if;
      if cmd /= "00000000" and busy /= '0' then
        fail("busy when a command comes");
      end if;
      if (ok = '1') /= (vd_q = 1) or (bad = '1') /= (vd_q = 0) then
        fail("verdict: ok = " & std_logic'image(ok) & ", bad = " & std_logic'image(bad)
             & ", expected " & integer'image(vd_q));
      end if;
      if st_p then
        check_status;
      end if;
      if rst = '1' then
        n_ex := 0;                                        -- (one due in this clock is out)
        vd   := -1;
      end if;
      vd_q     := vd;
      vd       := -1;
      now_c    := now_c + 1;
      in_valid <= '0';
      cmd      <= (others => '0');
      rst      <= '0';
      in_a     <= in_a + 4711;
      in_b     <= not in_b;
      if vd_q = -1 and busy = '0' then
        data <= not data;
      end if;
    end procedure;
  begin
    test_runner_setup(runner, runner_cfg);
    file_open(f, output_path & G_FILE, read_mode);
    tick;

    while not endfile(f) loop
      readline(f, l);
      read(l, dt);
      for i in 1 to dt loop
        tick;
      end loop;
      read(l, op);
      case op is
        when 0 =>
          ex(n_ex).due := now_c + LAT;
          read(l, v); in_a <= to_signed(v, SAMPLE_W);
          read(l, v); in_b <= to_signed(v, SAMPLE_W);
          read(l, ex(n_ex).ya); read(l, ex(n_ex).yb);
          read(l, ex(n_ex).sn); read(l, ex(n_ex).so);
          in_valid <= '1';
          n_ex := n_ex + 1;
        when 1 to 8 =>
          read(l, v); read(l, w);
          cmd(op) <= '1';
          data    <= s32(v);
          vd      := w;
          n_cmd   := n_cmd + 1;
          if w = 0 then
            n_bad := n_bad + 1;
          end if;
        when 10 =>
          for i in stv'range loop
            read(l, stv(i));
          end loop;
          st_p := true;
        when 9 =>
          rst   <= '1';
          n_rst := n_rst + 1;
        when others =>
          failure("bad vector file line, op " & integer'image(op));
      end case;
    end loop;
    file_close(f);
    for i in 1 to LAT + 2 loop
      tick;
    end loop;
    check_equal(n_ex, 0, "samples without an output");
    check_equal(n_err, 0, "differences from the model");
    info(integer'image(n_cmd) & " commands (" & integer'image(n_bad) & " rejected), "
         & integer'image(n_smp) & " samples, " & integer'image(n_st) & " status checks, "
         & integer'image(n_rst) & " resets");
    done <= true;
    test_runner_cleanup(runner);
  end process;
end architecture;
