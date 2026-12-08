-- Testbench of the MAX1000's EQ command layer max1000/rtl/eq/eq_ctl_m10.vhd.
--
-- The command sequence and the expected verdicts and status come from a vector file
-- written by the model (model/eq_iir_m10.py EqCtl; sim/tb/eq_m10/vunit_cfg.py), one
-- command per line (32-bit values as signed integers):
--
--   1 clear             start an upload (expect ok)
--   2 word ok           one word; ok = 1: expect ok and a write of `word` to the shadow
--                       bank at the next word index; 0: expect bad and no write
--   3 crc ok            commit
--   4 v                 bypass (expect ok)
--   5 bank byp open crc commits   check the status outputs
--   6 p                 engine: 1 = pause (no more samples), 0 = run; both wait 3 sample
--                       periods; 2 = run at once (with 7: a commit on the clock of the
--                       first sample after a pause)
--   7 ph                wait until the engine's sample counter is at phase ph (0 = its
--                       in_valid clock) before the next command: commits at every phase
--                       of a sample, including the in_valid clock and while it is busy
--
-- Each command waits until the layer is not busy plus a random 0..3 clocks, and holds
-- `data` until the next one.
--
-- An engine stand-in samples `bank` and `clear` at its in_valid every ENG_P clocks and is
-- busy for BUSY_N clocks from the next one, as eq_iir_m10, and checks the clear protocol
-- (p_eng). Every write must come while the engine is idle, at the expected address and
-- data; a monitor checks that no write goes to the active bank or to the bank of a
-- running sample.
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;
use ieee.math_real.all;
use std.textio.all;

library vunit_lib;
context vunit_lib.vunit_context;

library eq;

entity tb_eq_ctl_m10 is
  generic (
    runner_cfg   : string;
    output_path  : string;
    G_FILE       : string := "ctl_vectors.txt";
    G_STAGE_LOG2 : natural := 1;
    G_SEED       : natural := 1
  );
end entity;

architecture tb of tb_eq_ctl_m10 is
  constant AW       : natural := G_STAGE_LOG2 + 4;
  constant ENG_P    : natural := 97;
  constant BUSY_N : natural := 30;

  signal clk      : std_logic := '0';
  signal rst      : std_logic := '1';
  signal start, word, commit, set_byp : std_logic := '0';
  signal data     : std_logic_vector(31 downto 0) := (others => '0');
  signal busy, ok, bad : std_logic;
  signal eng_busy : std_logic := '0';
  signal bank, bypass, clear : std_logic;
  signal cw_en    : std_logic;
  signal cw_addr  : unsigned(AW downto 0);
  signal cw_data  : std_logic_vector(31 downto 0);
  signal st_crc   : std_logic_vector(31 downto 0);
  signal st_commits : unsigned(7 downto 0);
  signal st_open  : std_logic;

  signal eng_ph    : natural range 0 to ENG_P - 1 := 0;
  signal eng_pause : boolean := false;
  signal eng_bank  : std_logic := '0';      -- bank of the running (or last) sample
  signal n_smp, n_switch, n_clr, n_multi : natural := 0;
  signal done      : boolean := false;
begin
  clk <= not clk after 5 ns when not done;

  dut : entity eq.eq_ctl_m10
    generic map (G_STAGE_LOG2 => G_STAGE_LOG2)
    port map (
      clk => clk, rst => rst, start => start, word => word, commit => commit,
      set_byp => set_byp, data => data, busy => busy, ok => ok, bad => bad,
      eng_busy => eng_busy, bank => bank, bypass => bypass, clear => clear,
      cw_en => cw_en, cw_addr => cw_addr, cw_data => cw_data,
      st_crc => st_crc, st_commits => st_commits, st_open => st_open);

  -- Engine stand-in: in_valid at phase 0, busy from the next clock for BUSY_N clocks.
  -- It follows the commits from the clocked signals (the start strobe's flag, the commit
  -- counter), so its expectation is exact to the clock: the first sample after one or
  -- more commits has clear = the last commit's flag, and the bank switched if their
  -- number is odd; every other sample has clear = '0' and the bank of the previous one.
  p_eng : process (clk)
    variable last    : std_logic := '0';
    variable first   : boolean := true;
    variable up_flag : std_logic := '0';     -- the flag of the latest start
    variable live    : std_logic := '0';     -- the flag of the latest accepted commit
    variable n_cm    : natural := 0;         -- commits since the previous sample
    variable cm_seen : unsigned(7 downto 0) := (others => '0');
  begin
    if rising_edge(clk) then
      if st_commits /= cm_seen then          -- accepted on an earlier clock
        n_cm    := n_cm + to_integer(st_commits - cm_seen);
        cm_seen := st_commits;
        live    := up_flag;
      end if;
      if start = '1' then
        up_flag := data(0);
      end if;
      if eng_ph = ENG_P - 1 then eng_ph <= 0; else eng_ph <= eng_ph + 1; end if;
      if eng_ph = 0 and rst = '0' and not eng_pause then
        -- in_valid: sample bank and clear
        eng_busy <= '1';
        eng_bank <= bank;
        n_smp    <= n_smp + 1;
        if n_cm > 0 then
          check_equal(clear, live, "clear on the first sample after a commit");
          check(first or (bank /= last) = (n_cm mod 2 = 1), "bank after the commits");
        else
          check_equal(clear, '0', "clear on a sample without a commit");
          check(first or bank = last, "bank without a commit");
        end if;
        if bank /= last and not first then n_switch <= n_switch + 1; end if;
        if clear = '1' then n_clr <= n_clr + 1; end if;
        if n_cm > 1 then n_multi <= n_multi + 1; end if;
        n_cm  := 0;
        last  := bank;
        first := false;
      elsif eng_ph = BUSY_N then
        eng_busy <= '0';
      end if;
    end if;
  end process;

  -- writes: never to the active bank, never to the bank of a running sample
  p_mon : process (clk)
  begin
    if rising_edge(clk) then
      if cw_en = '1' then
        check(cw_addr(AW) /= bank, "write to the active bank");
        check(not (eng_busy = '1' and cw_addr(AW) = eng_bank),
              "write to the bank the running sample uses");
      end if;
    end if;
  end process;

  p_main : process
    file f       : text;
    variable l   : line;
    variable op, a, b, c, d, e : integer;
    variable seed1 : positive := G_SEED;
    variable seed2 : positive := 7;
    variable widx  : natural := 0;        -- word index in the open upload
    variable n_cmd : natural := 0;
    variable n_wait : natural := 0;       -- writes that waited for the engine
    variable sh_bank : std_logic;
    variable aligned : boolean := false;  -- op 7 just aligned the next command: no gap

    impure function urand(n : natural) return natural is   -- 0 .. n-1
      variable r : real;
    begin
      uniform(seed1, seed2, r);
      return integer(floor(r * real(n))) mod n;
    end function;

    procedure tick is
    begin
      wait until rising_edge(clk);
    end procedure;

    -- one command strobe; returns after the verdict clock
    procedure cmd(signal s : out std_logic; v : integer; exp_ok : boolean; msg : string) is
    begin
      if not aligned then
        while busy = '1' loop
          tick;
        end loop;
        for i in 1 to urand(4) loop
          tick;
        end loop;
      end if;
      aligned := false;
      data <=std_logic_vector(to_signed(v, 32));
      s    <= '1';
      tick;
      s    <= '0';
      sh_bank := not bank;
      tick;
      check_equal(ok, exp_ok, msg & ": ok");
      check_equal(bad, not exp_ok, msg & ": bad");
      n_cmd := n_cmd + 1;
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
        when 1 =>
          read(l, a);
          cmd(start, a, true, "start");
          widx := 0;
        when 2 =>
          read(l, a); read(l, b);
          cmd(word, a, b = 1, "word " & integer'image(widx));
          -- the write: with the verdict, or once the engine is no longer busy
          if b = 1 then
            for i in 1 to BUSY_N + 2 loop
              exit when cw_en = '1';
              check_equal(eng_busy, '1', "a write waits only while the engine is busy");
              if i = 1 then
                n_wait := n_wait + 1;
              end if;
              tick;
            end loop;
            check_equal(cw_en, '1', "write of word " & integer'image(widx));
            check_equal(cw_addr(AW - 1 downto 0), to_unsigned(widx, AW), "word address");
            check_equal(cw_addr(AW), sh_bank, "write into the shadow bank");
            check_equal(cw_data, std_logic_vector(to_signed(a, 32)), "word data");
            widx := widx + 1;
          else
            check_equal(cw_en, '0', "no write for a rejected word");
          end if;
        when 3 =>
          read(l, a); read(l, b);
          cmd(commit, a, b = 1, "commit");
        when 4 =>
          read(l, a);
          cmd(set_byp, a, true, "bypass");
        when 5 =>
          read(l, a); read(l, b); read(l, c); read(l, d); read(l, e);
          check_equal(bank, a = 1, "status: bank");
          check_equal(bypass, b = 1, "status: bypass");
          check_equal(st_open, c = 1, "status: upload open");
          check_equal(st_crc, std_logic_vector(to_signed(d, 32)), "status: crc");
          check_equal(st_commits, to_unsigned(e, 8), "status: commits");
        when 6 =>
          read(l, a);
          -- let a running sample finish, then hold the engine (or let it run)
          eng_pause <= a = 1;
          for i in 1 to 3 * ENG_P * boolean'pos(a /= 2) loop
            tick;
          end loop;
        when 7 =>
          read(l, a);
          while busy = '1' loop
            tick;
          end loop;
          while eng_ph /= a loop
            tick;
          end loop;
          aligned := true;
        when others =>
          failure("bad vector file line, op " & integer'image(op));
      end case;
    end loop;
    file_close(f);

    -- a few more samples so the last switch is seen
    eng_pause <= false;
    for i in 1 to 3 * ENG_P loop
      tick;
    end loop;
    info(integer'image(n_cmd) & " commands, " & integer'image(n_smp) & " engine samples, "
         & integer'image(n_switch) & " bank switches, " & integer'image(n_clr) & " with clear, "
         & integer'image(n_wait) & " writes waited for the engine, " & integer'image(n_multi)
         & " samples after more than one commit");
    check(n_switch > n_clr and n_clr > 0 and n_wait > 0 and n_multi > 0,
          "coverage: switches with and without clear, writes that waited, two commits");
    done <= true;
    test_runner_cleanup(runner);
  end process;

  test_runner_watchdog(runner, 200 ms);
end architecture;
