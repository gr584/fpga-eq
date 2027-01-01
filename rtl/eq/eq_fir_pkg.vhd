-- Types and constants of the EQ chain, FIR and IIR (docs/eq-fir-design.md).
-- The arrays have one element per bank and channel: index = bank & ch, so 0 = bank 0 ch A,
-- 1 = bank 0 ch B, 2 = bank 1 ch A, 3 = bank 1 ch B (eq_iir's stream numbers).
library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

use work.eq_pkg.all;

package eq_fir_pkg is

  constant FIR_TAP_W : natural := 18;     -- h = m * 2^-17
  constant FIR_SUM_W : natural := 45;     -- the whole result while sum |m| < 2^21
  constant FIR_D_W   : natural := 16;     -- a delay as the path words carry it

  subtype fir_tap_t is signed(FIR_TAP_W - 1 downto 0);
  subtype fir_sum_t is signed(FIR_SUM_W - 1 downto 0);
  type fir_sum_arr_t is array (0 to 3) of fir_sum_t;                        -- FIR bank & ch
  type fir_dly_arr_t is array (0 to 3) of sample_t;                         -- IIR bank & ch
  type fir_d_arr_t   is array (0 to 3) of unsigned(FIR_D_W - 1 downto 0);   -- IIR bank & ch

  -- node 0 of eq_iir's four streams, sample * 2^20: 2^3 * y, or a delay tap * 2^20
  constant NODE_W : natural := 48;
  type node_arr_t is array (0 to 3) of signed(NODE_W - 1 downto 0);         -- IIR bank & ch

  -- output taps ('Y') and the source of an IIR bank (path word; 0: keep the current one)
  subtype tap_t is std_logic_vector(1 downto 0);
  constant TAP_CHAIN : tap_t := "00";
  constant TAP_DRY   : tap_t := "01";
  constant TAP_FIR   : tap_t := "10";
  subtype src_t is std_logic_vector(1 downto 0);
  constant SRC_KEEP : src_t := "00";
  constant SRC_F0   : src_t := "01";
  constant SRC_F1   : src_t := "10";
  constant SRC_DLY  : src_t := "11";
  type src_arr_t is array (0 to 1) of src_t;                                -- IIR bank

  -- status of eq_block: the active path, then the uploads (eq_ctl's st_*)
  type eq_status_t is record
    tap     : tap_t;
    bank    : std_logic;                          -- the active IIR bank,
    src     : src_t;                              -- its source and delays
    d_a     : unsigned(FIR_D_W - 1 downto 0);
    d_b     : unsigned(FIR_D_W - 1 downto 0);
    change  : std_logic;                          -- a change is pending or running
    opn     : std_logic;                          -- an IIR upload is open
    crc0    : std_logic_vector(31 downto 0);      -- of each slot's upload; 0: empty
    crc1    : std_logic_vector(31 downto 0);
    commits : unsigned(31 downto 0);
    fopen   : std_logic;                          -- a FIR upload is open
    fbank   : std_logic;                          -- the bank of the last one
    fvalid  : std_logic_vector(1 downto 0);
    fcrc0   : std_logic_vector(31 downto 0);      -- of the seals; 0 while invalid
    fcrc1   : std_logic_vector(31 downto 0);
    seals   : unsigned(31 downto 0);
  end record;

  -- clocks from eq_block's in_valid to its out_valid, and the least distance of two in_valid
  function eq_lat(stage_log2, seg_log2 : natural) return natural;
  function eq_gap(stage_log2, seg_log2 : natural) return natural;

  -- The chain in the output period (eq_rx_asrc): it takes a sample EQ_T_IN clocks after
  -- out_tick. The resampler's is there by then: rd_valid comes 33 clocks after the tick and
  -- the sample less than 300 later (asrc_dp_core).
  constant EQ_T_IN  : natural := 410;
  constant MUTE_LAT : natural := 6;                 -- soft_mute, behind the chain
  -- output periods from a sample's out_tick to the one at which the transmitter takes it
  function eq_periods(stage_log2, seg_log2, out_div : natural) return natural;

end package;

package body eq_fir_pkg is

  constant IIR_EXTRA : natural := 27;     -- eq_iir: 20 clocks per stage and these
  constant FIR_EXTRA : natural := 66;     -- eq_fir: one clock per tap of a segment and these

  function eq_lat(stage_log2, seg_log2 : natural) return natural is
  begin
    return 2 ** seg_log2 + FIR_EXTRA + 20 * 2 ** stage_log2 + IIR_EXTRA;
  end function;

  function eq_gap(stage_log2, seg_log2 : natural) return natural is
    constant FIR : natural := 2 ** seg_log2 + FIR_EXTRA + 8;       -- eq_iir reads for 8 clocks
    constant IIR : natural := 20 * 2 ** stage_log2 + IIR_EXTRA;
  begin
    if FIR > IIR then return FIR; end if;
    return IIR;
  end function;

  function eq_periods(stage_log2, seg_log2, out_div : natural) return natural is
  begin
    return (EQ_T_IN + eq_lat(stage_log2, seg_log2) + MUTE_LAT + out_div - 1) / out_div;
  end function;

end package body;
