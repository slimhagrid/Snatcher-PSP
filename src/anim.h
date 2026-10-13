#ifndef ANIM_H
#define ANIM_H
#include <stdint.h>
#include "sgp.h"
#include "vdp.h"

/* Object / animation VM of the original game (SUBCODE $F7F0 object update, $EDA0 sprite builder); see tools/animvm.py, the reference
 * this port is compared with. */
#define ANIM_OBJECTS 64
#define ANIM_MAX_SPRITES 64

typedef struct {
    int act, w4, p16, p18, f25, f26, f27, t2a, f4f, f4e, f1c;
    uint32_t cdwait;                         /* commands $99 / $9A: wait until the CD time reaches this (BCD MM SS FF 00) */
    unsigned i28;
    int32_t x, y, e, r12, v40, v44;          /* 16.16 */
    uint32_t base, script, frame;            /* absolute addresses in the overlay ($28000..), 0 = none */
    int parent, child, sib;
    uint8_t raw[0x50];                       /* the object's other bytes ($17, $24, $2C ...): only the shooting stage module uses them */
} AnimObj;

typedef struct {                             /* a palette / fade queue slot (SUBCODE $E41A / $E4B4), see tools/animvm.py PalQueue */
    int used, id, delay, dest, cnt, step;
    uint32_t ptr, start;
} PalSlot;

typedef struct {
    const uint8_t *ov;                       /* overlay bytes */
    uint32_t ov_len;
    const uint8_t *sys;                      /* the sub CPU program (SUBCODE, loaded at $D400): item pictures keep their data there */
    uint32_t sys_base, sys_len;
    const uint8_t *up_data;                  /* the data the running upload list points into (offsets are relative to its load address) */
    uint32_t up_len;
    AnimObj obj[ANIM_OBJECTS];
    uint32_t rng;
    int cam_ax, cam_ay, cam_bx, cam_by;      /* what camera-bound sprites add (GA $26 / $28 / $2A / $2C) */
    int hs[2], vs[2];                        /* plane A / B scroll as the VDP wants it */
    struct { uint8_t t, step; uint32_t ptr; } ev[7];     /* event engine ($8E00): type byte, step, payload pointer */
    uint8_t wbuf[4][0x2000];                 /* Word RAM buffers $B8000 / $BA000 / $BC000 / $BE000 the events work in */
    int reg16;                               /* plane size register chosen by the entry (-1 = default 32 x 64) */
    int win_style;                           /* $7893: the dialogue window style the last entry that set one chose (0 camera mode $0F, 1 $14, 2+ $16); persists across scenes */
    unsigned cam_word;                       /* $8F00: low byte running, bit 8 = replace once (commands $8C-$8F, update $F470) */
    uint32_t cam_jump[4], cam_acc[4];        /* $8F18 / $8F1C / $8F28 / $8F2C and $8F30-$8F3C: x A, y A, x B, y B in 16.16 */
    int cam_vel[4];                          /* $8F02 / $8F04 / $8F06 / $8F08: signed 8.8 pixels per frame */
    unsigned frame_no;
    PalSlot pal[12];
    uint8_t buf[256];                        /* the palette buffer at $B6100 (the first 128 bytes are CRAM) */
    uint8_t cram_cur[128], cram_shown[128];  /* CRAM is shown one step after the buffer */
    int f78ca;                               /* set by the scene change, cleared by the first palette pass: command $88 is ignored while set */
    int snd_bits;                            /* sound driver status ($1511E): command $A9 waits for bit 1 */
    uint32_t cd_time;                        /* the CD track time as BCD MM SS FF 00 ($787A); $FFFFFFFF = no clock, waits count as reached */
    int flag788b;                            /* set by animation commands $9B / $9C */
    int fx_on;                               /* the scroll-effect engine (fx.c) ran this frame: it owns the scroll words of the Vdp */
    int cam_mode_a, cam_mode_b;              /* $8F0A / $8F0B: scroll-effect modes the main program runs ($E060 / $E070), set by command $A8 */
    int clear_all;                           /* record type 8 (plane size): VDP memory wiped before the uploads */
    int clear_planes;                        /* $7887: the scene change makes the main CPU clear both name tables ($C000 / $E000, $1000 bytes) unless $788B bit 1 */
    int f7866, f788a;                        /* scene-change flags: $A3 sets $7866 (whole palette cleared, standard colours 0-7), $AE sets $788A bit 1 (colours 0-15 cleared too), $A4 sets bit 0 (the next change leaves the palette alone) */
    const uint8_t *ups;                      /* the entry's upload list: { u16 vram, u16 delay, u32 overlay offset } */
    int nup, upl_i, upl_delay, uploading, bad_uploads;
} Scene;

/* Start entry `entry`: resets the VDP (empty VRAM), spawns the objects, queues the palette payloads. The pictures arrive through scene_step: one
 * upload entry per frame (plus its delay); objects and palettes wait until the list is done - as in the original. latency = frames before the
 * first upload (0 normally); snd_bits = sound driver status (3 = a sound is playing). */
void scene_init(Scene *s, const Sgp *p, int entry, Vdp *v, int latency, int snd_bits);
/* In the game the scene state lives on from one scene call to the next (VRAM, palette buffer, scroll): scene_reset once at the start, then for
 * every scene change scene_change (command $0F: objects and palette queue cleared, colours 16-63 blacked out) and scene_enter (command $12). */
void scene_reset(Scene *s, int snd_bits);
/* animation commands $9D (effect), $9F (PCM sound), $AD (music) call this: kind 0 music, 1 effect, 2 PCM sound */
void scene_set_sound_hook(void (*hook)(int kind, int id));
/* what the shooting stage module ($1208E, src/gun.c) calls in the rest of the sub program */
void scene_sound(int kind, int id);                    /* kind 0 music, 1 effect, 2 PCM sound */
void scene_palette_clear(Scene *s);                    /* $E4A0 */
void scene_event(Scene *s, uint32_t payload);          /* $E81A */
void scene_camera(Scene *s, unsigned mode, unsigned jump_bx, unsigned jump_by);   /* $F3F8 with the jump words $8F28 / $8F2C */
void scene_change(Scene *s);
void scene_enter(Scene *s, const Sgp *p, int entry, int latency);
/* command $09 (object control: 0 start, 1 freeze, 2 start hidden, 4 mark, 5 delete) and its wait variant (3) */
void scene_obj_ctl(Scene *s, int sub, int slot);
int scene_obj_wait(Scene *s, int slot);          /* 1 when the object has finished (command $98) or is gone; clears the flag */
void scene_palette(Scene *s, uint32_t payload);   /* queue a palette payload (the original's $E41A) */
/* SYS 8 / queue command $15: start item picture `entry` of the SUBCODE pack (slot 1 object) at position `pos` of the table at $144C6 */
void scene_item(Scene *s, const Sgp *items, int entry, int pos);
int scene_busy(const Scene *s);                   /* uploads still running */
void scene_step(Scene *s, Vdp *v);
static inline void scene_ev_reset(Scene *s) { for (int i = 0; i < 7; i++) s->ev[i].t = 0; }
/* Write the sprite attribute table, the horizontal scroll table, VSRAM and CRAM into the VDP. Returns the number of sprites. */
int scene_apply(const Scene *s, Vdp *v);

#endif
