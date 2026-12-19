#ifndef AUDIO_H
#define AUDIO_H
#include <stdint.h>

/* Audio engine: one mixer thread feeding a 44.1 kHz stereo hardware channel. Sources:
 *   - the CD-audio track (SAD1 ADPCM streams written by tools/audioconv.py, data/audio/cdNN.sad),
 *   - later: voice clips, sound effects, the FM / PSG music renderer. */
#define AUDIO_RATE 44100

int audio_init(void);                      /* starts the mixer thread; 0 on success (the game also runs silently when it fails) */
int audio_ready(void);

void audio_cd_play(int track);             /* play track `track` once (MSCPLAY1); a missing file counts as an immediately finished track */
void audio_cd_stop(void);
int audio_cd_playing(void);
uint32_t audio_cd_time(void);              /* track-relative time as BCD MM SS FF 00 (75 frames a second) while playing, else 0xFFFFFFFF */

/* Music and sound effects: the original sound drivers' chip writes, replayed on the emulated YM2612 / SN76489 / RF5C164 (src/snd.c).
 * `id` is the number the script commands MUSIC / SFX carry: $3F-$7A music (looping), $01-$3E effects; MUSIC $FF stops the music (fade out). */
void audio_music(int id);                  /* start (or stop, id $FF / 0) the music */
void audio_sfx(int id);                    /* start a sound effect on the second channel ($3D stops it) */
void audio_set_mix(int voice_pct, int music_pct, int duck_pct);   /* OPTIONS > AUDIO MIX: levels of voices / PCM sounds and of music / effects / CD tracks in percent;
                                                                      * duck_pct: the level the music / effects / CD fall to while a voice clip plays (100 = no ducking) */
void audio_set_mono(int mono);             /* options: SOUND MODE MONO */
int audio_music_playing(void);
int audio_sfx_playing(void);

/* Voices: MSG ids index the clip table (data/snd/voice.*), PCM ids the sound table (pcm.*). One voice plays at a time. */
void audio_voice(int msg_id);              /* start the voice clip of message `msg_id` (nothing when it has none) */
void audio_pcm(int pcm_id);                /* PCM sound command: ignored while a voice / PCM sound plays, like the original */
int audio_voice_playing(void);
void audio_voice_stop(void);

int audio_selftest(char *out, int n);      /* decodes the first blocks of data/audio/cd02.sad and reports (headless test) */

#endif
