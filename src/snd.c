#include "snd.h"
#include <string.h>

static uint32_t rd32(const uint8_t *p) { return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24); }

#define HDR 20

void snd_restart(Snd *s)
{
    ym_reset(&s->ym);
    psg_reset(&s->psg);
    if (s->ram_init) memcpy(s->ram, s->ram_init, sizeof s->ram); else memset(s->ram, 0, sizeof s->ram);
    rf5c_reset(&s->pcm, s->ram);
    s->pos = 0;
    s->frame = 0;
    s->spf_acc = 0;
    s->frame_left = 0;
    s->done = 0;
    s->loops = 0;
}

int snd_open(Snd *s, const uint8_t *log, size_t len, const uint8_t *ram_image)
{
    memset(s, 0, sizeof *s);
    if (len < HDR || memcmp(log, "SND1", 4) != 0) return -1;
    s->nev = rd32(log + 4);
    s->loop_ev = rd32(log + 8);
    s->total = rd32(log + 12);
    s->loop_frame = rd32(log + 16);
    if (HDR + 6ull * s->nev > len) return -2;
    s->log = log;
    s->len = len;
    s->ram_init = ram_image;
    s->vol = 256;
    ym_init();
    snd_restart(s);
    return 0;
}

static void apply(Snd *s, const uint8_t *e)
{
    int kind = e[2];
    if (kind <= 3) ym_write(&s->ym, kind, e[3]);
    else if (kind == 4) psg_write(&s->psg, e[3]);
    else if (kind == 5) rf5c_write(&s->pcm, e[3], e[4]);
    else if (kind == 6) rf5c_ram_write(&s->pcm, e[3] | (e[4] << 8), e[5]);
}

/* start the next 59.92 Hz frame: apply its events and work out how many chip samples it lasts (53267 / 59.92, with the fraction carried) */
static void frame_begin(Snd *s)
{
    while (s->pos < s->nev) {
        const uint8_t *e = s->log + HDR + 6 * (size_t)s->pos;
        if ((uint32_t)(e[0] | (e[1] << 8)) > s->frame) break;
        apply(s, e);
        s->pos++;
    }
    uint64_t want = (uint64_t)(SND_NATIVE_RATE * 65536.0 / SND_FPS) + s->spf_acc;
    s->frame_left = (int)(want >> 16);
    s->spf_acc = want & 0xFFFF;
}

static void frame_end(Snd *s)
{
    s->frame++;
    if (s->pos >= s->nev && s->frame >= s->total) {
        if (s->loop_ev != 0xFFFFFFFFu) {
            s->pos = s->loop_ev;
            s->frame = s->loop_frame;
            s->loops++;
        } else {
            s->done = 1;
        }
    }
}

int snd_render(Snd *s, int16_t *out, int n)
{
    static int32_t ml[2048], mr[2048], pm[2048];
    static int16_t ymb[2048 * 2];
    int done = 0;
    while (done < n && !s->done) {
        if (s->frame_left <= 0) frame_begin(s);
        int k = n - done;
        if (k > s->frame_left) k = s->frame_left;
        if (k > 2048) k = 2048;
        ym_run(&s->ym, ymb, k);
        int extra = psg_active(&s->psg) || rf5c_active(&s->pcm);
        if (extra) {
            memset(pm, 0, sizeof(int32_t) * (size_t)k);
            memset(ml, 0, sizeof(int32_t) * (size_t)k);
            memset(mr, 0, sizeof(int32_t) * (size_t)k);
            psg_run(&s->psg, SND_NATIVE_RATE, pm, k);
            rf5c_run(&s->pcm, SND_NATIVE_RATE, ml, mr, k);
        }
        for (int i = 0; i < k; i++) {
            int l = ymb[2 * i], r = ymb[2 * i + 1];
            if (extra) { l += pm[i] + ml[i]; r += pm[i] + mr[i]; }
            if (s->vol != 256) { l = l * s->vol >> 8; r = r * s->vol >> 8; }
            out[2 * (done + i)] = (int16_t)(l > 32767 ? 32767 : l < -32768 ? -32768 : l);
            out[2 * (done + i) + 1] = (int16_t)(r > 32767 ? 32767 : r < -32768 ? -32768 : r);
        }
        done += k;
        s->frame_left -= k;
        if (s->frame_left <= 0) frame_end(s);
    }
    return done;
}
