#ifndef GAME_H
#define GAME_H
#include <stdint.h>

/* The game engine: the original script interpreter (spvm.c) drives scenes (anim.c / vdp.c), the dialogue window and the command menu. */
#define GAME_DATA "ms0:/PSP/GAME/SnatcherPSP/data"

int game_init(void);                             /* loads font, file table, the first script; 0 on success */
void game_set_analog(int x, int y);              /* the analog nub, 0-255 (128 = centre), before game_frame */
void game_set_ff(int on);                        /* fast-forward held (R trigger) */
void game_frame(unsigned buttons);              /* one 60 Hz tick; buttons = PSP_CTRL_* */
void game_render(void);                          /* draws the 256x224 picture into texbuf */
const char *game_status(void);                   /* one line of debug text */
int game_frames(void);
int game_walk_done(void);                        /* data/walk: the unattended playthrough ended (game over, error, stall, frame limit) */
void game_report(char *out, int n);              /* counters for the headless test */

#endif
