/* What the XIAO knows about the FPGA's health beyond its latest record: whether it runs, and
 * if not, why; a log of what happened; its supplies over each second. It also decides when the
 * XIAO may talk to the FPGA: only while the lock wire has been high for MONITOR_STEADY_MS
 * without a dip. Until then, and again from any dip on, the UART output floats: a high lock wire
 * proves that the FPGA has power, is configured and has its clock.
 *
 * It puts three things together: the status records (fpga_link), the PLL's lock on its own
 * wire (lock_wire), and the supply rails (board). */
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "fpga_proto.h"
#include "lock_wire.h"

#define MONITOR_STALE_MS 500    /* one record comes per 85 ms */
#define MONITOR_STEADY_MS 100   /* the lock wire high for this long: the UART output goes on */
#define MONITOR_EVENTS   12

typedef enum {
    FPGA_NOT_SEEN,      /* no record since the XIAO started, and the wire not driven */
    FPGA_RUNNING,       /* the lock is steady and records arrive */
    FPGA_STARTING,      /* the PLL locked just now: the lock not steady yet, or no record since */
    FPGA_NO_RECORDS,    /* the PLL is locked, but no records arrive: the UART */
    FPGA_UNLOCKED,      /* the FPGA holds the wire low: the PLL has no lock */
    FPGA_NO_POWER,      /* the wire is low and the 3.3 V rail is down */
    FPGA_SILENT,        /* no records, and nothing drives the wire: it is open, or the FPGA
                           lost its configuration */
    FPGA_WRONG_FORMAT,  /* it sends records of another format: the two builds don't match */
    FPGA_WIRE_FAULT,    /* records arrive although the lock wire is low: it is open or shorted.
                           The FPGA runs, but the UART output stays off */
} fpga_state_t;

const char *fpga_state_name(fpga_state_t s);

typedef enum {
    EV_LOCK_LOST,       /* the FPGA counted one or more lock losses */
    EV_CONFIGURED,      /* it was configured again (its uptime restarted) */
    EV_SILENT,          /* records stopped; `state` says why */
    EV_BACK,            /* they came back, with no reset in between */
} event_kind_t;

typedef struct {
    event_kind_t kind;
    int64_t at_us;              /* esp_timer time */
    fpga_state_t state;         /* EV_SILENT */
    uint32_t gap_ms;            /* between the records on both sides (not EV_SILENT) */
    uint32_t losses, wd, tests; /* EV_LOCK_LOST: how many this time */
    double out_us;              /* EV_LOCK_LOST: time unlocked by the FPGA's own count, of
                                   the last loss; 0: not known */
    double wire_us;             /* the same on the lock wire; 0: no dip seen there */
    float vu_min, v33_min;      /* the rails' lowest reading around it (XIAO); 0: unknown */
    float dip15_min;            /* the 3.3 V rail by the FPGA; 0: unknown */
} event_t;

typedef struct {
    fpga_state_t state;
    lock_wire_t wire;
    bool tx_on;                 /* the UART output to the FPGA is driven: commands go out */
    uint32_t lost;              /* records missing by their sequence numbers */
    fpga_window_t window;       /* the FPGA's rails over the last second that had records */
    double last_out_us;         /* the FPGA's last and longest time unlocked; 0: none, or */
    double max_out_us;          /* its clock not measured yet */
    double wd_clock_hz;         /* CFGMCLK as last measured; 0: not yet */
    int n_events;               /* in `events`, the newest first */
    uint32_t events_total;
    event_t events[MONITOR_EVENTS];
} monitor_t;

/* First of all, before the board's ADC and the link, which report to the monitor. */
void monitor_init(void);

/* After the link's start: from here on the monitor judges, and switches the UART output. */
void monitor_start(void);

/* fpga_link, for every status record. */
void monitor_record(const fpga_status_t *st);

/* fpga_link: a record of another format came. */
void monitor_wrong_format(void);

/* board, once a second, when it publishes the rails: the FPGA's window ends too. */
void monitor_second(void);

void monitor_get(monitor_t *m);
