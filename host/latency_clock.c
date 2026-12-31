/* Plays samples on one sound card and records another, and notes for both where they stood at
 * which time of this PC's clock. Runs on the test bed; host/latency_clock.py builds and starts it.
 *
 *   latency_clock PLAY_DEV REC_DEV SECONDS < samples (S32_LE stereo 48 kHz) > result
 *
 * Result: int64 rows[2], frames; then the rows of the player and of the recorder, each four
 * doubles: time (s, CLOCK_MONOTONIC, taken by the kernel as it read the card's position), position
 * (frames since the start), extra delay the driver reports (frames), length of the call (s); then
 * the recording (S32_LE stereo). */
#include <alsa/asoundlib.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#define FS 48000
#define MAXROWS 400000

typedef struct { double t, pos, extra, took; } row_t;
static row_t rows[2][MAXROWS];
static int64_t n_rows[2];

static void check(int r, const char *what)
{
    if (r < 0) {
        fprintf(stderr, "%s: %s\n", what, snd_strerror(r));
        exit(1);
    }
}

static double now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + 1e-9 * t.tv_nsec;
}

static snd_pcm_t *open_pcm(const char *dev, snd_pcm_stream_t dir, snd_pcm_uframes_t *buffer)
{
    snd_pcm_t *p;
    snd_pcm_hw_params_t *hw;
    snd_pcm_sw_params_t *sw;
    snd_pcm_uframes_t period = 480, bound;
    check(snd_pcm_open(&p, dev, dir, SND_PCM_NONBLOCK), dev);
    snd_pcm_hw_params_alloca(&hw);
    check(snd_pcm_hw_params_any(p, hw), "hw any");
    check(snd_pcm_hw_params_set_rate_resample(p, hw, 0), "no resampling");
    check(snd_pcm_hw_params_set_access(p, hw, SND_PCM_ACCESS_RW_INTERLEAVED), "access");
    check(snd_pcm_hw_params_set_format(p, hw, SND_PCM_FORMAT_S32_LE), "format");
    check(snd_pcm_hw_params_set_channels(p, hw, 2), "channels");
    check(snd_pcm_hw_params_set_rate(p, hw, FS, 0), "rate");
    check(snd_pcm_hw_params_set_buffer_size_near(p, hw, buffer), "buffer");
    check(snd_pcm_hw_params_set_period_size_near(p, hw, &period, NULL), "period");
    check(snd_pcm_hw_params(p, hw), "hw params");
    snd_pcm_sw_params_alloca(&sw);
    check(snd_pcm_sw_params_current(p, sw), "sw current");
    check(snd_pcm_sw_params_get_boundary(sw, &bound), "boundary");
    check(snd_pcm_sw_params_set_start_threshold(p, sw, bound), "start threshold");
    check(snd_pcm_sw_params_set_tstamp_mode(p, sw, SND_PCM_TSTAMP_ENABLE), "time stamps");
    check(snd_pcm_sw_params_set_tstamp_type(p, sw, SND_PCM_TSTAMP_TYPE_MONOTONIC), "monotonic");
    check(snd_pcm_sw_params(p, sw), "sw params");
    return p;
}

/* where the card is now; appl: frames written or read so far */
static void look(int k, snd_pcm_t *p, int64_t appl, snd_pcm_uframes_t buffer)
{
    snd_pcm_status_t *s;
    snd_htimestamp_t h;
    snd_pcm_status_alloca(&s);
    double t0 = now();
    check(snd_pcm_status(p, s), "status");
    double t1 = now();
    if (snd_pcm_status_get_state(s) != SND_PCM_STATE_RUNNING) {
        fprintf(stderr, "%s stopped (%s)\n", k ? "the recorder" : "the player",
                snd_pcm_state_name(snd_pcm_status_get_state(s)));
        exit(1);
    }
    snd_pcm_status_get_htstamp(s, &h);
    int64_t avail = snd_pcm_status_get_avail(s), delay = snd_pcm_status_get_delay(s);
    if (n_rows[k] == MAXROWS)
        return;
    row_t *r = &rows[k][n_rows[k]++];
    r->t = h.tv_sec + 1e-9 * h.tv_nsec;
    r->pos = k ? appl + avail : appl - ((int64_t)buffer - avail);
    r->extra = k ? delay - avail : delay - ((int64_t)buffer - avail);
    r->took = t1 - t0;
    /* the kernel keeps the older time while the position is the same: earlier is right, later is not */
    if (r->t < t0 - 0.02 || r->t > t1 + 1e-5) {
        fprintf(stderr, "a time stamp outside its call: %.6f not in %.6f .. %.6f\n", r->t, t0, t1);
        exit(1);
    }
}

int main(int argc, char **argv)
{
    if (argc != 4)
        return 2;
    int64_t n_rec = (int64_t)(atof(argv[3]) * FS), n_play = 0, cap = 1 << 20, w = 0, r = 0;
    int32_t *x = malloc(cap * 8), *y = malloc(n_rec * 8);
    for (size_t k; (k = fread(x + 2 * n_play, 8, cap - n_play, stdin)) > 0;) {
        n_play += k;
        if (n_play == cap)
            x = realloc(x, (cap *= 2) * 8);
    }
    snd_pcm_uframes_t b_play = 8192, b_rec = 24000;
    snd_pcm_t *rec = open_pcm(argv[2], SND_PCM_STREAM_CAPTURE, &b_rec);
    snd_pcm_t *play = open_pcm(argv[1], SND_PCM_STREAM_PLAYBACK, &b_play);
    if (n_play < n_rec + 2 * (int64_t)b_play) {
        fprintf(stderr, "too few samples to play\n");
        return 1;
    }
    snd_pcm_sframes_t k = snd_pcm_writei(play, x, b_play);
    check(k, "write");
    w += k;
    check(snd_pcm_start(rec), "start recording");
    check(snd_pcm_start(play), "start playing");
    /* until its first interrupt (10 ms) the ICE1724 may report the position of an earlier recording,
     * and one such reading would shift all later ones by a buffer */
    const struct timespec nap = {0, 300000}, first = {0, 60000000};
    nanosleep(&first, NULL);
    while (r < n_rec) {
        look(0, play, w, b_play);
        look(1, rec, r, b_rec);
        k = snd_pcm_writei(play, x + 2 * w, n_play - w < 2048 ? n_play - w : 2048);
        if (k != -EAGAIN) {
            check(k, "write");
            w += k;
        }
        k = snd_pcm_readi(rec, y + 2 * r, n_rec - r < 2048 ? n_rec - r : 2048);
        if (k != -EAGAIN) {
            check(k, "read");
            r += k;
        }
        nanosleep(&nap, NULL);
    }
    snd_pcm_drop(play);
    snd_pcm_drop(rec);
    fwrite(n_rows, 8, 2, stdout);
    fwrite(&r, 8, 1, stdout);
    fwrite(rows[0], sizeof(row_t), n_rows[0], stdout);
    fwrite(rows[1], sizeof(row_t), n_rows[1], stdout);
    fwrite(y, 8, r, stdout);
    return 0;
}
