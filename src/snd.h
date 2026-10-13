#ifndef SND_H
#define SND_H
#include <stdint.h>
#include <stddef.h>
#include "ym2612.h"
#include "psg.h"
#include "rf5c.h"

/* Sound-log player. A log (SND1, written by tools/sndlog.py) holds the chip register writes the original sound drivers made while playing one
 * music or sound-effect id, stamped with the 59.92 Hz V-int frame they happened in; the player feeds them to the YM2612 / SN76489 / RF5C164 cores.
 *   header  'SND1', u32 nevents, u32 loop_event (0xFFFFFFFF = plays once), u32 total_frames, u32 loop_frame
 *   event   u16 frame (absolute V-int frame), u8 kind, u8 a, u8 b, u8 c
 *           kind 0-3 YM2612 port (a = value), 4 PSG (a = value), 5 PCM chip register (a = reg, b = value), 6 PCM wave RAM byte (a | b << 8 = index, c = value) */
#define SND_NATIVE_RATE YM_RATE            /* the player renders at the YM2612 rate */
#define SND_FPS 59.92

typedef struct {
    Ym ym;
    Psg psg;
    Rf5c pcm;
    const uint8_t *ram_init;               /* 64 KB wave RAM at the start (shared kit image) */
    uint8_t ram[65536];
    const uint8_t *log;
    size_t len;
    uint32_t nev, loop_ev, total, loop_frame;
    uint32_t pos, frame;                   /* next event, current frame */
    uint64_t spf_acc;                      /* sample error accumulator for the non-integer samples per frame */
    int frame_left;                        /* samples of the current frame still to render */
    int done, loops;
    int vol;                               /* 0-256 */
} Snd;

int snd_open(Snd *s, const uint8_t *log, size_t len, const uint8_t *ram_image);   /* 0 on success */
void snd_restart(Snd *s);
/* renders n frames at SND_NATIVE_RATE into out (stereo int16); returns the number of frames produced (less than n once a non-looping log ended) */
int snd_render(Snd *s, int16_t *out, int n);

#endif
