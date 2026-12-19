#include "audio.h"
#include "snd.h"
#include <pspaudio.h>
#include <pspiofilemgr.h>
#include <pspkernel.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MIX_FRAMES 1024
#define DATA_ROOT "ms0:/PSP/GAME/SnatcherPSP/data"
#define DATA_AUDIO DATA_ROOT "/audio"
#define DATA_SND DATA_ROOT "/snd"

/* ---------------------------------------------------------------- SAD1 stream decoder */
static const int8_t IDX_TAB[16] = { -1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8 };
static const int16_t STEP_TAB[89] = {
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253,
    279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660,
    4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767 };

#define SAD_BF 1024
#define RB_BLOCKS 16

typedef struct {
    SceUID fd;
    uint32_t rate, total, nblocks, block_bytes;
    int ch;
    uint32_t next_block;                      /* next block to decode */
    uint8_t *rb;                              /* read buffer: RB_BLOCKS blocks */
    uint32_t rb_first, rb_n;
    int16_t pcm[SAD_BF * 2];                  /* the decoded block, interleaved */
    int pcm_n, pcm_pos;
    uint32_t phase, step;                     /* resampling: 16.16 */
    int16_t a[2], b[2];                       /* source frames around the read position */
    uint32_t consumed;                        /* source frames used so far */
} Stream;

static unsigned rd32(const uint8_t *p) { return p[0] | (p[1] << 8) | (p[2] << 16) | ((unsigned)p[3] << 24); }

static void decode_channel(const uint8_t *q, int16_t *out, int stride)
{
    int pred = (int16_t)(q[0] | (q[1] << 8)), index = q[2];
    if (index > 88) index = 88;
    out[0] = (int16_t)pred;
    const uint8_t *n = q + 4;
    for (int i = 1; i < SAD_BF; i++) {
        int code = (i - 1) & 1 ? n[(i - 1) / 2] >> 4 : n[(i - 1) / 2] & 15;
        int step = STEP_TAB[index];
        int vp = step >> 3;
        if (code & 4) vp += step;
        if (code & 2) vp += step >> 1;
        if (code & 1) vp += step >> 2;
        pred += (code & 8) ? -vp : vp;
        if (pred > 32767) pred = 32767;
        if (pred < -32768) pred = -32768;
        index += IDX_TAB[code];
        if (index < 0) index = 0;
        if (index > 88) index = 88;
        out[i * stride] = (int16_t)pred;
    }
}

static void stream_close(Stream *s)
{
    if (s->fd >= 0) sceIoClose(s->fd);
    free(s->rb);
    memset(s, 0, sizeof *s);
    s->fd = -1;
}

static int stream_open(Stream *s, const char *path)
{
    memset(s, 0, sizeof *s);
    s->fd = sceIoOpen(path, PSP_O_RDONLY, 0);
    if (s->fd < 0) return -1;
    uint8_t h[32];
    if (sceIoRead(s->fd, h, 32) != 32 || memcmp(h, "SAD1", 4) != 0) { stream_close(s); return -2; }
    s->rate = rd32(h + 4);
    s->ch = h[8];
    s->total = rd32(h + 12);
    s->nblocks = rd32(h + 16);
    s->block_bytes = rd32(h + 20);
    if ((s->ch != 1 && s->ch != 2) || s->block_bytes == 0 || s->block_bytes > 2 * (4 + SAD_BF / 2) || s->rate == 0) { stream_close(s); return -3; }
    s->rb = (uint8_t *)malloc((size_t)RB_BLOCKS * s->block_bytes);
    if (!s->rb) { stream_close(s); return -4; }
    s->step = (uint32_t)(((uint64_t)s->rate << 16) / AUDIO_RATE);
    s->pcm_pos = s->pcm_n = 0;
    s->phase = 65536;                         /* the first output frame fetches the first source frame */
    return 0;
}

/* next source frame; returns 0 at the end of the stream */
static int stream_frame(Stream *s, int16_t *lr)
{
    if (s->pcm_pos >= s->pcm_n) {
        if (s->next_block >= s->nblocks) return 0;
        if (s->next_block < s->rb_first || s->next_block >= s->rb_first + s->rb_n) {
            uint32_t want = s->nblocks - s->next_block;
            if (want > RB_BLOCKS) want = RB_BLOCKS;
            int got = sceIoRead(s->fd, s->rb, want * s->block_bytes);
            if (got < (int)s->block_bytes) return 0;
            s->rb_first = s->next_block;
            s->rb_n = (uint32_t)got / s->block_bytes;
        }
        const uint8_t *blk = s->rb + (size_t)(s->next_block - s->rb_first) * s->block_bytes;
        for (int c = 0; c < s->ch; c++) decode_channel(blk + (size_t)c * (4 + SAD_BF / 2), s->pcm + c, s->ch);
        s->pcm_n = SAD_BF;
        if (s->next_block + 1 == s->nblocks) {
            uint32_t used = s->total - s->next_block * SAD_BF;
            if (used < SAD_BF) s->pcm_n = (int)used;
        }
        s->pcm_pos = 0;
        s->next_block++;
        if (s->pcm_n == 0) return 0;
    }
    int16_t *p = s->pcm + (size_t)s->pcm_pos * (size_t)s->ch;
    lr[0] = p[0];
    lr[1] = s->ch == 2 ? p[1] : p[0];
    s->pcm_pos++;
    s->consumed++;
    return 1;
}

/* adds `frames` output frames of the stream to mix (int32 stereo); returns 0 when the stream ended */
static int stream_mix(Stream *s, int32_t *mix, int frames, int vol)
{
    for (int i = 0; i < frames; i++) {
        while (s->phase >= 65536) {
            s->a[0] = s->b[0]; s->a[1] = s->b[1];
            if (!stream_frame(s, s->b)) return 0;
            s->phase -= 65536;
        }
        if (s->step == 65536) {
            mix[2 * i] += s->b[0] * vol >> 8;
            mix[2 * i + 1] += s->b[1] * vol >> 8;
        } else {
            int f = (int)(s->phase >> 8);
            int l = s->a[0] + ((s->b[0] - s->a[0]) * f >> 8), r = s->a[1] + ((s->b[1] - s->a[1]) * f >> 8);
            mix[2 * i] += l * vol >> 8;
            mix[2 * i + 1] += r * vol >> 8;
        }
        s->phase += s->step;
    }
    return 1;
}

/* ---------------------------------------------------------------- music / effect sources: chip-write logs on the emulated sound chips */
#define SND_STEP ((uint32_t)(((uint64_t)SND_NATIVE_RATE << 16) / AUDIO_RATE))      /* chip samples per output sample, 16.16 */

typedef struct {
    Snd snd;
    uint8_t *log;
    size_t len;
    int id;
    volatile int active;                       /* 0 idle, 1 playing */
    int fade, fade_total;                      /* output samples left in a fade-out (0 = none) */
    int16_t buf[2 * 1024];
    int n, pos;
    int16_t a[2], b[2];
    uint32_t phase;
} SndSrc;

static SndSrc g_mus, g_sfx;
static uint8_t g_prio[128];                    /* effect priorities ($FF6142 table of the main program): an effect is ignored while a higher one plays */
static int g_sfx_prio;
static int16_t g_fade_tab[64];
static uint8_t *g_kit;                         /* 64 KB wave RAM image the logs start from */
typedef struct { uint8_t *log; size_t len; int id; } Pending;

/* hand a loaded buffer to the mixer thread (and take it there): short critical sections with interrupts off, so neither side sees half a record */
static void publish(Pending volatile *dst, uint8_t *b, size_t n, int id)
{
    int st = sceKernelCpuSuspendIntr();
    uint8_t *old = dst->log;
    dst->log = b;
    dst->len = n;
    dst->id = id;
    sceKernelCpuResumeIntr(st);
    free(old);
}

static uint8_t *take(Pending volatile *src, Pending *out)
{
    int st = sceKernelCpuSuspendIntr();
    uint8_t *b = src->log;
    if (b) { out->log = b; out->len = src->len; out->id = src->id; src->log = NULL; }
    sceKernelCpuResumeIntr(st);
    return b;
}
static Pending volatile g_pend_mus, g_pend_sfx;
static volatile int g_mus_fade, g_sfx_stop, g_mono;

static void src_close(SndSrc *s)
{
    s->active = 0;
    free(s->log);
    s->log = NULL;
}

static int src_open(SndSrc *s, uint8_t *log, size_t len, int id)
{
    src_close(s);
    if (snd_open(&s->snd, log, len, g_kit) != 0) { free(log); return -1; }
    s->log = log;
    s->len = len;
    s->id = id;
    s->fade = s->fade_total = 0;
    s->n = s->pos = 0;
    s->phase = 65536;
    s->a[0] = s->a[1] = s->b[0] = s->b[1] = 0;
    s->active = 1;
    return 0;
}

static int src_frame(SndSrc *s, int16_t *lr)
{
    if (s->pos >= s->n) {
        s->n = snd_render(&s->snd, s->buf, 1024);
        s->pos = 0;
        if (s->n <= 0) return 0;
    }
    lr[0] = s->buf[2 * s->pos];
    lr[1] = s->buf[2 * s->pos + 1];
    s->pos++;
    return 1;
}

static void src_mix(SndSrc *s, int32_t *mix, int frames, int vol)
{
    for (int i = 0; i < frames; i++) {
        while (s->phase >= 65536) {
            s->a[0] = s->b[0]; s->a[1] = s->b[1];
            if (!src_frame(s, s->b)) { s->active = 0; return; }
            s->phase -= 65536;
        }
        int f = (int)(s->phase >> 8);
        int l = s->a[0] + ((s->b[0] - s->a[0]) * f >> 8), r = s->a[1] + ((s->b[1] - s->a[1]) * f >> 8);
        int v = vol;
        if (s->fade_total) {                       /* the original ramps the operators' total levels up: linear in dB over 86 frames */
            v = vol * g_fade_tab[(s->fade_total - s->fade) * 63 / s->fade_total] >> 8;
            if (--s->fade <= 0) { s->active = 0; return; }
        }
        mix[2 * i] += l * v >> 8;
        mix[2 * i + 1] += r * v >> 8;
        s->phase += SND_STEP;
    }
}

static uint8_t *load_file(const char *path, size_t *len)
{
    SceUID fd = sceIoOpen(path, PSP_O_RDONLY, 0);
    if (fd < 0) return NULL;
    SceOff n = sceIoLseek(fd, 0, PSP_SEEK_END);
    sceIoLseek(fd, 0, PSP_SEEK_SET);
    uint8_t *b = (uint8_t *)malloc((size_t)n);
    size_t got = 0;
    while (b && got < (size_t)n) {
        int k = sceIoRead(fd, b + got, (size_t)n - got > 65536 ? 65536u : (unsigned)((size_t)n - got));
        if (k <= 0) break;
        got += (size_t)k;
    }
    sceIoClose(fd);
    if (!b || got != (size_t)n) { free(b); return NULL; }
    *len = got;
    return b;
}

/* ---------------------------------------------------------------- voice clips and PCM sounds: 8 bit samples at their own rates */
typedef struct {
    uint8_t *blob;                             /* segments { u16 rate, u16 0, u32 n, int8 samples[n] } */
    size_t len;
    volatile int active;
    int seg_off, n, pos;                       /* current segment: blob offset of its samples, sample count, read position */
    uint32_t phase, step;
    int env, pan;
    int clip;                                  /* 1: a voice clip (MSG), which ducks the music; 0: a PCM sound */
    int8_t a, b;
} Voice;

static Voice g_voice;
static Pending volatile g_pend_voice;
static volatile int g_voice_stop;
static uint8_t *g_vidx, *g_pidx;               /* voice.idx / pcm.idx */
static unsigned g_vcount, g_pcount;

static int voice_seg(Voice *v, int off)
{
    if ((size_t)off + 8 > v->len) return 0;
    unsigned rate = (unsigned)(v->blob[off] | (v->blob[off + 1] << 8));
    unsigned n = rd32(v->blob + off + 4);
    if (!rate || (size_t)off + 8 + n > v->len) return 0;
    v->seg_off = off + 8;
    v->n = (int)n;
    v->pos = 0;
    v->step = (uint32_t)(((uint64_t)rate << 16) / AUDIO_RATE);
    v->phase = 65536;
    return 1;
}

static void voice_open(Voice *v, Pending *p)
{
    free(v->blob);
    memset(v, 0, sizeof *v);
    v->blob = p->log;
    v->len = p->len;
    v->env = p->id & 255;
    v->pan = (p->id >> 8) & 255;
    v->clip = (p->id >> 16) & 1;
    v->active = voice_seg(v, 0);
}

static int voice_sample(Voice *v, int8_t *s)
{
    while (v->pos >= v->n) {                   /* next segment */
        if (!voice_seg(v, v->seg_off + v->n)) return 0;
    }
    *s = (int8_t)v->blob[v->seg_off + v->pos++];
    return 1;
}

/* the mix levels (OPTIONS > AUDIO MIX): voice clips / PCM sounds and music / effects / CD tracks, 256 = as recorded */
/* The voice clips are 8 bit and recorded quietly (median level about -29 dBFS RMS, the music tracks about -17 dBFS), so "as recorded" left the voices 9 dB or more
 * below the music. BALANCED therefore raises the voices to 220 %, keeps music / effects / CD at 70 % and ducks them to 55 % while a voice clip plays
 * (voices end up about 3 dB above the music instead of 9 dB below it). */
static volatile int g_vol_voice = 563, g_vol_music = 179, g_duck = 140;

void audio_set_mix(int voice_pct, int music_pct, int duck_pct)
{
    g_vol_voice = voice_pct * 256 / 100;
    g_vol_music = music_pct * 256 / 100;
    g_duck = duck_pct * 256 / 100;
}

/* the sum of the sources can pass full scale once the voices are raised: above 3/4 of it the level bends smoothly towards 32767 instead of clipping hard */
static inline int16_t soft_limit(int v)
{
    const int T = 24576, K = 32767 - T;
    int a = v < 0 ? -v : v;
    if (a > T) {
        int over = a - T;
        a = T + (int)((int64_t)K * over / (over + K));
    }
    return (int16_t)(v < 0 ? -a : a);
}

static void voice_mix(Voice *v, int32_t *mix, int frames)
{
    int lg = v->env * (v->pan & 15) * 128 / (255 * 15) * g_vol_voice >> 8, rg = v->env * (v->pan >> 4) * 128 / (255 * 15) * g_vol_voice >> 8;
    for (int i = 0; i < frames; i++) {
        while (v->phase >= 65536) {
            v->a = v->b;
            if (!voice_sample(v, &v->b)) { v->active = 0; return; }
            v->phase -= 65536;
        }
        int f = (int)(v->phase >> 8);
        int s = v->a * 256 + (v->b - v->a) * f;          /* 8.8 */
        mix[2 * i] += s * lg >> 8;
        mix[2 * i + 1] += s * rg >> 8;
        v->phase += v->step;
    }
}

static void voice_request(const uint8_t *idx, unsigned count, int id, int clip)
{
    if (!idx || (unsigned)id >= count) return;
    const uint8_t *e = idx + 8 + 16 * (unsigned)id;
    unsigned off = rd32(e), size = rd32(e + 4);
    if (!size) return;
    uint8_t *b = (uint8_t *)malloc(size);
    if (!b) return;
    SceUID fd = sceIoOpen(idx == g_vidx ? DATA_SND "/voice.dat" : DATA_SND "/pcm.dat", PSP_O_RDONLY, 0);
    if (fd < 0) { free(b); return; }
    sceIoLseek(fd, off, PSP_SEEK_SET);
    unsigned got = 0;
    while (got < size) {
        int k = sceIoRead(fd, b + got, size - got > 65536 ? 65536u : size - got);
        if (k <= 0) break;
        got += (unsigned)k;
    }
    sceIoClose(fd);
    if (got != size) { free(b); return; }
    publish(&g_pend_voice, b, size, e[8] | (e[9] << 8) | (clip << 16));         /* env, pan and the clip flag packed into the id field */
}

/* ---------------------------------------------------------------- mixer thread */
static volatile int g_ready, g_quit;
static SceUID g_thread = -1;
static Stream g_cd;
static volatile int g_cd_state;                /* 0 idle, 1 playing */
static volatile int g_cd_req;                  /* >0: start track, -1: stop (consumed by the thread) */
static volatile uint32_t g_cd_pos;             /* source frames played, at the track's sample rate */
static volatile uint32_t g_cd_rate = AUDIO_RATE;

static int16_t g_out[2][MIX_FRAMES * 2] __attribute__((aligned(64)));

static void handle_requests(void)
{
    int req = g_cd_req;
    if (!req) return;
    g_cd_req = 0;
    if (g_cd.fd >= 0) stream_close(&g_cd);
    g_cd.fd = -1;
    g_cd_pos = 0;
    if (req > 0) {
        char path[96];
        snprintf(path, sizeof path, DATA_AUDIO "/cd%02d.sad", req);
        if (stream_open(&g_cd, path) == 0) {
            g_cd_rate = g_cd.rate;
            g_cd_state = 1;
            return;
        }
    }
    g_cd_state = 0;
}

static int audio_thread(SceSize args, void *argp)
{
    (void)args; (void)argp;
    int ch = sceAudioChReserve(PSP_AUDIO_NEXT_CHANNEL, MIX_FRAMES, PSP_AUDIO_FORMAT_STEREO);
    if (ch < 0) { g_ready = -1; return 0; }
    g_ready = 1;
    static int32_t mix[MIX_FRAMES * 2];
    int buf = 0, dump_blocks = 0, duck_cur = 256;
    SceUID dump = -1;
    {
        SceUID t = sceIoOpen(DATA_ROOT "/audio_dump", PSP_O_RDONLY, 0);
        if (t >= 0) { sceIoClose(t); sceIoMkdir(DATA_ROOT "/out", 0777); dump = sceIoOpen(DATA_ROOT "/out/audio.raw", PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0777); }
    }
    while (!g_quit) {
        handle_requests();
        memset(mix, 0, sizeof mix);
        { Pending p; if (take(&g_pend_mus, &p)) src_open(&g_mus, p.log, p.len, p.id); }
        { Pending p; if (take(&g_pend_sfx, &p)) src_open(&g_sfx, p.log, p.len, p.id); }
        if (g_mus_fade) { g_mus_fade = 0; if (g_mus.active && !g_mus.fade_total) { g_mus.fade_total = g_mus.fade = AUDIO_RATE * 86 / 60; } }
        if (g_sfx_stop) { g_sfx_stop = 0; if (g_sfx.active) src_close(&g_sfx); }
        if (g_voice_stop) { g_voice_stop = 0; g_voice.active = 0; }
        { Pending p; if (take(&g_pend_voice, &p)) voice_open(&g_voice, &p); }
        if (g_mus.active) src_mix(&g_mus, mix, MIX_FRAMES, g_vol_music);
        if (g_sfx.active) src_mix(&g_sfx, mix, MIX_FRAMES, g_vol_music);
        if (g_cd_state && g_cd.fd >= 0) {
            if (!stream_mix(&g_cd, mix, MIX_FRAMES, g_vol_music)) { stream_close(&g_cd); g_cd.fd = -1; g_cd_state = 0; }
            else g_cd_pos = g_cd.consumed;
        }
        {   /* duck: while a voice clip plays the music / effects / CD (mixed so far) go down quickly (ramped over this block, no click) and come back slowly */
            int target = (g_voice.active && g_voice.clip) ? g_duck : 256, next = duck_cur;
            if (target < duck_cur) next = target;
            else if (target > duck_cur) next = duck_cur + 5 > target ? target : duck_cur + 5;
            if (duck_cur != 256 || next != 256)
                for (int i = 0; i < MIX_FRAMES; i++) {
                    int g = duck_cur + (next - duck_cur) * i / MIX_FRAMES;
                    mix[2 * i] = mix[2 * i] * g >> 8;
                    mix[2 * i + 1] = mix[2 * i + 1] * g >> 8;
                }
            duck_cur = next;
        }
        if (g_voice.active) voice_mix(&g_voice, mix, MIX_FRAMES);           /* the voice goes in after the duck */
        int16_t *o = g_out[buf];
        if (g_mono) for (int i = 0; i < MIX_FRAMES; i++) mix[2 * i] = mix[2 * i + 1] = (mix[2 * i] + mix[2 * i + 1]) / 2;
        for (int i = 0; i < MIX_FRAMES * 2; i++) {
            int v = mix[i];
            o[i] = g_vol_voice > 256 ? soft_limit(v) : (int16_t)(v > 32767 ? 32767 : v < -32768 ? -32768 : v);      /* ORIGINAL stays bit for bit as recorded */
        }
        if (dump >= 0) {                                   /* data/audio_dump: the first 40 s of the mix as raw stereo s16 (test) */
            sceIoWrite(dump, o, sizeof(int16_t) * 2 * MIX_FRAMES);
            if (++dump_blocks >= 40 * AUDIO_RATE / MIX_FRAMES) { sceIoClose(dump); dump = -1; }
        }
        sceAudioOutputBlocking(ch, PSP_AUDIO_VOLUME_MAX, o);
        buf ^= 1;
    }
    sceAudioChRelease(ch);
    return 0;
}

int audio_init(void)
{
    if (g_thread >= 0) return g_ready < 0 ? -1 : 0;
    g_cd.fd = -1;
    for (int i = 0; i < 64; i++) g_fade_tab[i] = (int16_t)(256.0f * powf(10.0f, -74.0f * (float)i / 63.0f / 20.0f));
    g_kit = (uint8_t *)calloc(1, 65536);
    {
        size_t n;
        uint8_t *pr = load_file(DATA_SND "/prio.bin", &n);
        if (pr && n >= 128) memcpy(g_prio, pr, 128);
        free(pr);
    }
    {
        size_t n;
        uint8_t *k = load_file(DATA_SND "/kit.bin", &n);
        if (k && n == 65536) { free(g_kit); g_kit = k; } else free(k);
    }
    g_vidx = load_file(DATA_SND "/voice.idx", &(size_t){0});
    g_pidx = load_file(DATA_SND "/pcm.idx", &(size_t){0});
    g_vcount = g_vidx ? rd32(g_vidx + 4) : 0;
    g_pcount = g_pidx ? rd32(g_pidx + 4) : 0;
    g_thread = sceKernelCreateThread("audio", audio_thread, 0x12, 0x4000, PSP_THREAD_ATTR_USER, NULL);
    if (g_thread < 0) return -1;
    sceKernelStartThread(g_thread, 0, NULL);
    for (int i = 0; i < 100 && g_ready == 0; i++) sceKernelDelayThread(2000);
    return g_ready == 1 ? 0 : -1;
}

int audio_ready(void) { return g_ready == 1; }

void audio_cd_play(int track)
{
    if (g_ready != 1) return;
    g_cd_state = 1;                              /* playing from this moment (time 0): the thread opens the file */
    g_cd_pos = 0;
    g_cd_req = track > 0 ? track : -1;
}

void audio_cd_stop(void)
{
    if (g_ready != 1) return;
    g_cd_state = 0;
    g_cd_req = -1;
}

int audio_cd_playing(void) { return g_ready == 1 && g_cd_state != 0; }

uint32_t audio_cd_time(void)
{
    if (!audio_cd_playing()) return 0xFFFFFFFFu;
    uint32_t n = (uint32_t)(((uint64_t)g_cd_pos * 75) / g_cd_rate);
    uint32_t ff = n % 75, ss = n / 75 % 60, mm = n / 4500;
#define BCD(v) ((((v) / 10) << 4) | ((v) % 10))
    return (BCD(mm) << 24) | (BCD(ss) << 16) | (BCD(ff) << 8);
}

void audio_music(int id)
{
    if (g_ready != 1) return;
    if (id <= 0 || id >= 0xF0) { g_mus_fade = 1; return; }
    if (g_mus.active && !g_mus.fade_total && g_mus.id == id) return;     /* the same music is already playing: the sequencer just goes on (checked on the original) */
    if (g_pend_mus.log && g_pend_mus.id == id) return;
    char path[96];
    snprintf(path, sizeof path, DATA_SND "/%02x.snd", id);
    size_t n;
    uint8_t *b = load_file(path, &n);
    if (!b) return;
    publish(&g_pend_mus, b, n, id);
}

void audio_sfx(int id)
{
    if (g_ready != 1) return;
    if (id == 0x3D || id <= 0) { g_sfx_stop = 1; g_sfx_prio = 0; return; }
    int prio = (id >= 0x32 && id < 0x3F) ? g_prio[id] : 0;
    if (prio && prio < g_sfx_prio && audio_sfx_playing()) return;      /* a lower priority effect does not interrupt a higher one */
    g_sfx_prio = prio;
    char path[96];
    snprintf(path, sizeof path, DATA_SND "/%02x.snd", id);
    size_t n;
    uint8_t *b = load_file(path, &n);
    if (!b) return;
    publish(&g_pend_sfx, b, n, id);
}

void audio_set_mono(int mono) { g_mono = mono; }

int audio_music_playing(void) { return g_ready == 1 && (g_mus.active || g_pend_mus.log); }
int audio_sfx_playing(void) { return g_ready == 1 && (g_sfx.active || g_pend_sfx.log); }

void audio_voice(int msg_id)
{
    if (g_ready != 1) return;
    voice_request(g_vidx, g_vcount, msg_id, 1);
}

void audio_pcm(int pcm_id)
{
    if (g_ready != 1 || audio_voice_playing()) return;
    voice_request(g_pidx, g_pcount, pcm_id, 0);
}

int audio_voice_playing(void) { return g_ready == 1 && (g_voice.active || g_pend_voice.log); }
void audio_voice_stop(void) { g_voice_stop = 1; }

int audio_selftest(char *out, int n)
{
    Stream s;
    if (stream_open(&s, DATA_AUDIO "/cd02.sad") != 0) { snprintf(out, (size_t)n, "audio selftest: cd02.sad missing"); return -1; }
    int32_t mix[256 * 2];
    memset(mix, 0, sizeof mix);
    int ok = stream_mix(&s, mix, 256, 256);
    int peak = 0;
    for (int i = 0; i < 512; i++) { int v = mix[i] < 0 ? -mix[i] : mix[i]; if (v > peak) peak = v; }
    snprintf(out, (size_t)n, "audio selftest: %u frames @ %u Hz, %d ch, mixed ok=%d peak=%d", (unsigned)s.total, (unsigned)s.rate, s.ch, ok, peak);
    stream_close(&s);
    return 0;
}
