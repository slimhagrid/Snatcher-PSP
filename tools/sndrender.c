/* Host renderer for SND1 logs (tests the chip cores without a PSP):  sndrender in.snd [ram.bin] out.wav [seconds]
 * Renders at the native YM2612 rate (53267 Hz), stereo 16 bit. A looping log is rendered for `seconds` (default: until it ends, at most 120 s). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../src/snd.h"

static void le32(unsigned char *p, unsigned v) { p[0] = v; p[1] = v >> 8; p[2] = v >> 16; p[3] = v >> 24; }

int main(int argc, char **argv)
{
    if (argc < 3) { fprintf(stderr, "usage: sndrender in.snd [ram.bin] out.wav [seconds]\n"); return 1; }
    const char *in = argv[1], *ramf = NULL, *outf;
    int ai = 2;
    if (argc >= 4 && strstr(argv[2], ".wav") == NULL) { ramf = argv[2]; ai = 3; }
    outf = argv[ai];
    double secs = argc > ai + 1 ? atof(argv[ai + 1]) : 0;
    FILE *f = fopen(in, "rb");
    if (!f) { perror(in); return 1; }
    fseek(f, 0, SEEK_END); long len = ftell(f); fseek(f, 0, SEEK_SET);
    unsigned char *log = malloc(len);
    if (fread(log, 1, len, f) != (size_t)len) return 1;
    fclose(f);
    unsigned char *ram = NULL;
    if (ramf) { ram = malloc(65536); f = fopen(ramf, "rb"); if (!f || fread(ram, 1, 65536, f) != 65536) { fprintf(stderr, "ram image\n"); return 1; } fclose(f); }
    static Snd s;
    if (snd_open(&s, log, len, ram) != 0) { fprintf(stderr, "bad log\n"); return 1; }
    long maxn = (long)((secs > 0 ? secs : 120) * SND_NATIVE_RATE);
    int16_t *buf = malloc(sizeof(int16_t) * 2 * (size_t)maxn);
    long n = 0;
    while (n < maxn && !s.done) {
        int k = snd_render(&s, buf + 2 * n, maxn - n > 4096 ? 4096 : (int)(maxn - n));
        if (k <= 0) break;
        n += k;
        if (secs <= 0 && s.loops) break;
    }
    FILE *o = fopen(outf, "wb");
    unsigned char h[44] = "RIFF....WAVEfmt \x10\0\0\0\1\0\2\0....\0\0\0\0\4\0\x10\0data....";
    le32(h + 4, 36 + n * 4); le32(h + 24, SND_NATIVE_RATE); le32(h + 28, SND_NATIVE_RATE * 4); le32(h + 40, n * 4);
    fwrite(h, 1, 44, o); fwrite(buf, 4, n, o); fclose(o);
    fprintf(stderr, "%s: %ld samples (%.1f s), loops %d\n", outf, n, (double)n / SND_NATIVE_RATE, s.loops);
    return 0;
}
