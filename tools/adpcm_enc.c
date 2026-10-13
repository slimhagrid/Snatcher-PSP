/* WAV (16 bit PCM, mono or stereo) -> SAD1 (IMA ADPCM with per-block predictor, see src/audio.c for the decoder).
 *   gcc -O2 -o adpcm_enc tools/adpcm_enc.c
 *   adpcm_enc in.wav out.sad [rate_divisor]      rate_divisor 1 (default) or 2: average pairs of frames (half the sample rate)
 * Block = 1024 frames: per channel s16 predictor (= the first sample), u8 step index, u8 0, then 1023 nibbles (low nibble first), padded to 512 bytes. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define BF 1024

static const int step_tab[89] = {
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253,
    279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660,
    4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767 };
static const int idx_tab[16] = { -1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8 };

static int clamp16(int v) { return v > 32767 ? 32767 : v < -32768 ? -32768 : v; }

/* state after decoding `code` */
static void step_state(int code, int *pred, int *index)
{
    int step = step_tab[*index];
    int vp = step >> 3;
    if (code & 4) vp += step;
    if (code & 2) vp += step >> 1;
    if (code & 1) vp += step >> 2;
    *pred = clamp16(*pred + ((code & 8) ? -vp : vp));
    *index += idx_tab[code];
    if (*index < 0) *index = 0;
    if (*index > 88) *index = 88;
}

static int nearest_code(int sample, int pred, int index)
{
    int step = step_tab[index];
    int diff = sample - pred, code = 0;
    if (diff < 0) { code = 8; diff = -diff; }
    if (diff >= step) { code |= 4; diff -= step; }
    step >>= 1;
    if (diff >= step) { code |= 2; diff -= step; }
    step >>= 1;
    if (diff >= step) code |= 1;
    return code;
}

/* error of the best continuation over the next `depth` samples (the two nearest codes at each step) */
static long best_cost(const int *x, int n, int pred, int index, int depth)
{
    if (depth == 0 || n == 0) return 0;
    int c = nearest_code(x[0], pred, index);
    int alt = (c & 7) == 7 ? c - 1 : c + 1;
    long best = -1;
    for (int k = 0; k < 2; k++) {
        int code = k ? alt : c, p = pred, i = index;
        step_state(code, &p, &i);
        long e = (long)(x[0] - p) * (x[0] - p) + best_cost(x + 1, n - 1, p, i, depth - 1);
        if (best < 0 || e < best) best = e;
    }
    return best;
}

/* the code for x[0] that gives the smallest error over x[0..2] */
static int encode_nibble(const int *x, int n, int *pred, int *index)
{
    int c = nearest_code(x[0], *pred, *index);
    int alt = (c & 7) == 7 ? c - 1 : c + 1;
    int bestc = c;
    long best = -1;
    for (int k = 0; k < 2; k++) {
        int code = k ? alt : c, p = *pred, i = *index;
        step_state(code, &p, &i);
        long e = (long)(x[0] - p) * (x[0] - p) + best_cost(x + 1, n - 1, p, i, 2);
        if (best < 0 || e < best) { best = e; bestc = code; }
    }
    step_state(bestc, pred, index);
    return bestc;
}

static uint32_t rd32(const uint8_t *p) { return p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24); }
static uint16_t rd16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }

int main(int argc, char **argv)
{
    if (argc < 3) { fprintf(stderr, "usage: adpcm_enc in.wav out.sad [rate_divisor]\n"); return 1; }
    int div = argc > 3 ? atoi(argv[3]) : 1;
    FILE *f = fopen(argv[1], "rb");
    if (!f) { perror(argv[1]); return 1; }
    fseek(f, 0, SEEK_END);
    long len = ftell(f);
    fseek(f, 0, SEEK_SET);
    uint8_t *w = malloc((size_t)len);
    if (fread(w, 1, (size_t)len, f) != (size_t)len) return 1;
    fclose(f);
    int ch = 0;
    uint32_t rate = 0;
    const uint8_t *data = NULL;
    uint32_t dlen = 0;
    for (long p = 12; p + 8 <= len;) {
        uint32_t sz = rd32(w + p + 4);
        if (!memcmp(w + p, "fmt ", 4)) { ch = rd16(w + p + 10); rate = rd32(w + p + 12); if (rd16(w + p + 8) != 1 || rd16(w + p + 22) != 16) { fprintf(stderr, "not 16 bit PCM\n"); return 1; } }
        if (!memcmp(w + p, "data", 4)) { data = w + p + 8; dlen = sz; if (p + 8 + dlen > (unsigned long)len) dlen = (uint32_t)(len - p - 8); break; }
        p += 8 + sz + (sz & 1);
    }
    if (!data || (ch != 1 && ch != 2)) { fprintf(stderr, "bad wav\n"); return 1; }
    uint32_t frames_in = dlen / (2u * (unsigned)ch);
    uint32_t frames = frames_in / (unsigned)div;
    int16_t *pcm = malloc((size_t)frames * (size_t)ch * 2);
    for (uint32_t i = 0; i < frames; i++)
        for (int c = 0; c < ch; c++) {
            int acc = 0;
            for (int k = 0; k < div; k++) acc += (int16_t)rd16(data + 2 * ((size_t)(i * (unsigned)div + (unsigned)k) * (size_t)ch + (size_t)c));
            pcm[(size_t)i * (size_t)ch + (size_t)c] = (int16_t)(acc / div);
        }
    uint32_t nblocks = (frames + BF - 1) / BF;
    uint32_t block_bytes = (uint32_t)ch * (4 + BF / 2);
    FILE *o = fopen(argv[2], "wb");
    uint8_t hdr[32] = { 'S', 'A', 'D', '1' };
    uint32_t r = rate / (uint32_t)div;
    memcpy(hdr + 4, &r, 4);
    hdr[8] = (uint8_t)ch;
    hdr[10] = BF & 255; hdr[11] = BF >> 8;
    memcpy(hdr + 12, &frames, 4);
    memcpy(hdr + 16, &nblocks, 4);
    memcpy(hdr + 20, &block_bytes, 4);
    uint32_t none = 0xFFFFFFFFu;
    memcpy(hdr + 24, &none, 4);
    fwrite(hdr, 1, 32, o);
    int pred[2] = { 0, 0 }, index[2] = { 0, 0 };
    uint8_t *blk = malloc(block_bytes);
    for (uint32_t b = 0; b < nblocks; b++) {
        memset(blk, 0, block_bytes);
        for (int c = 0; c < ch; c++) {
            uint8_t *q = blk + (size_t)c * (4 + BF / 2);
            uint32_t base = b * BF;
            int first = base < frames ? pcm[(size_t)base * (size_t)ch + (size_t)c] : 0;
            pred[c] = first;
            q[0] = (uint8_t)(first & 255); q[1] = (uint8_t)((first >> 8) & 255); q[2] = (uint8_t)index[c];
            for (int i = 1; i < BF; i++) {
                int look[3];
                for (int j = 0; j < 3; j++) {
                    uint32_t fi = base + (uint32_t)(i + j);
                    look[j] = (fi < frames && i + j < BF + 3) ? pcm[(size_t)fi * (size_t)ch + (size_t)c] : pred[c];
                }
                int code = encode_nibble(look, 3, &pred[c], &index[c]);
                int n = i - 1;
                if (n & 1) q[4 + n / 2] |= (uint8_t)(code << 4); else q[4 + n / 2] = (uint8_t)code;
            }
        }
        fwrite(blk, 1, block_bytes, o);
    }
    fclose(o);
    fprintf(stderr, "%s: %u frames @ %u Hz, %d ch, %u blocks\n", argv[2], frames, r, ch, nblocks);
    return 0;
}
