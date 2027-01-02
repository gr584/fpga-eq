/* What the XIAO knows about the FPGA's health beyond its latest record: whether it runs, and
 * if not, why; what happened to it (its last 32 lock losses, which the FPGA itself stores, and
 * the last 64 events that only the XIAO can see, among them its own times without Wi-Fi); its supplies over each second. It also decides when the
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
#include "wifi.h"

#define MONITOR_STALE_MS 500    /* one record comes per 21 ms */
#define MONITOR_STEADY_MS 100   /* the lock wire high for this long: the UART output goes on */
#define MONITOR_EVENTS   64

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
    EV_CONFIGURED,      /* the FPGA was configured again: its counters and its stored lock losses
                           start afresh; `before` keeps the counters */
    EV_SILENT,          /* records stopped; `state` says why */
    EV_BACK,            /* they came back, from the same configuration (if a lock loss stopped them,
                           it is in the losses) */
    EV_WIFI,            /* the XIAO was without a Wi-Fi address, and has one again: one event for it all */
} event_kind_t;

/* The rails' lowest readings around an event; 0: unknown. */
typedef struct {
    float vu, v33;              /* by the XIAO */
    float dip15;                /* the 3.3 V rail by the FPGA */
} rail_mins_t;

/* A time without a Wi-Fi address that is over. */
typedef struct {
    int64_t lasted_us;
    wifi_cause_t cause;
    uint8_t reason;             /* the driver's; 0: none */
    esp_err_t err;
    uint32_t driver_restarts;
    bool test;                  /* somebody wanted it so (wifi_test_off) */
} wifi_outage_t;

typedef struct {
    event_kind_t kind;
    int64_t at_us;              /* esp_timer time; EV_WIFI: of its end */
    fpga_state_t state;         /* EV_SILENT */
    uint32_t gap_ms;            /* between the records on both sides (not EV_SILENT) */
    double wire_us;             /* how long the lock wire was low; 0: no dip seen */
    rail_mins_t low;
    union {
        struct {                /* EV_CONFIGURED: the last record before it */
            uint32_t losses, wd, tests, uptime_s, build_id;
            double max_out_us;  /* the longest loss; 0: none, or unknown */
        } before;
        wifi_outage_t wifi;     /* EV_WIFI; the rest up to here stays 0 */
    };
} event_t;

typedef struct {
    fpga_loss_t fpga;           /* as the FPGA stored it */
    int64_t at_us;              /* esp_timer time: to about 1 s, better if `seen` */
    double out_us;              /* time unlocked; 0: CFGMCLK not measured yet */
    double after_us;            /* since the start of the loss before; 0: unknown, or over 30 s */
    bool seen;                  /* it happened while the XIAO watched: `low` is known */
    rail_mins_t low;            /* around the losses between the same two records */
    bool last;                  /* the last of these: the rest is known */
    uint32_t gap_ms;            /* between the two records */
    double wire_us;             /* how long the lock wire was low; 0: no dip seen */
} loss_t;

typedef struct {
    fpga_state_t state;
    lock_wire_t wire;
    bool tx_on;                 /* the UART output to the FPGA is driven: commands go out */
    uint32_t lost;              /* records missing by their sequence numbers */
    fpga_window_t window;       /* the FPGA's rails over the last second that had records */
    double lowest[FPGA_RAILS];  /* their lowest readings since the XIAO's start or the FPGA's configuration; 0: none */
    double last_out_us;         /* the FPGA's last and longest time unlocked; 0: none, not */
    double max_out_us;          /* received yet, or its clock not measured yet */
    double wd_clock_hz;         /* CFGMCLK as last measured; 0: not yet */
    uint32_t events_total;      /* the XIAO's own, since its start */
} monitor_t;

/* What happened, the newest first. */
typedef struct {
    bool have_losses;           /* false: no record from the FPGA yet */
    uint32_t losses_total;      /* since its configuration; the list may lag by 0.7 s */
    int n_losses;
    loss_t losses[FPGA_LOSSES];
    uint32_t events_total;
    int n_events;
    event_t events[MONITOR_EVENTS];
} monitor_events_t;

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

/* online.c: there is an address again. */
void monitor_wifi_outage(const wifi_outage_t *o);

void monitor_get(monitor_t *m);

/* Too big for a stack (about 9 KB). */
void monitor_get_events(monitor_events_t *m);
