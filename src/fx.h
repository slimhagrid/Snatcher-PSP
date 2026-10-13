#ifndef FX_H
#define FX_H
#include <stdint.h>
#include "vdp.h"

/* The scroll-effect engine of the original main program ($A8 camera modes: banded parallax, screen wipes / shakes): the main CPU code $FF0AD4-$FF3D7C
 * (V-int uploads, the mode state machine $FF332C, the H-int handlers) translated to C by tools/m68k2c_main.py (src/fx_gen.c) and run on a 64 KB image of the main
 * RAM. The VDP writes it makes go to the game's Vdp; the horizontal interrupts it would take are played per scanline, which gives the raster stretches
 * (Vdp.seg) the renderer draws. */
typedef struct {
    int ax, ay, bx, by;          /* the camera the sub CPU hands over (GA $26 / $28 / $2A / $2C): plane A x / y, plane B x / y */
} FxCamera;

void fx_init(void);                              /* once: the code image and the start values of the engine's RAM */
void fx_scene_change(void);                      /* scene change ($F5E8): the sub CPU's clear request ($F3F8 with $FC) and the engine's state go back to idle */
void fx_step(void);                              /* once per scene frame, after the animation commands ran (the age of the scene) */
void fx_command(int d);                          /* animation command $A8 d ($F3F8): scroll modes 3-6 / $FD (B) and 7+ (A), $FF / $FC clear */
int fx_active(void);                             /* 1 while an effect runs (the renderer then takes the stretches in Vdp.seg) */
void fx_frame(Vdp *v, const FxCamera *cam);      /* one V-int plus the scanline interrupts of the frame: updates the Vdp (scroll words, registers) and Vdp.seg / Vdp.nseg */

#endif
