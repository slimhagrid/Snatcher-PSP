#ifndef SGP_H
#define SGP_H
#include <stddef.h>
#include <stdint.h>
#include "vdp.h"

/* A .sgp scene pack written by tools/gfxpack.py (SGP3): per scene entry an upload list (with frame delays), final and initial CRAM, objects, links
 * and palette-queue payloads, plus the raw DATA overlay
 * (loaded at $28000 on the Sega CD) that the LZ chunks, frame tables and animation scripts live in. */
#define SGP_BASE 0x28000u                /* overlay load address: pointers inside the data are absolute */

typedef struct {
    uint8_t *data;
    size_t size;
    unsigned nentries, entry_offs, data_off, data_len;
    unsigned base;                       /* load address of the data: SGP_BASE for the DATA overlays, $D400 for the SUBCODE pack (item pictures) */
} Sgp;

typedef struct {
    int nup, has_pal, has_map;
    const uint8_t *cram;                 /* 128 bytes: the entry's final palette (still pictures) */
    const uint8_t *init_cram;            /* 128 bytes: CRAM before the scene starts */
    const uint8_t *ups;                  /* nup x { u16 vram, u16 delay, u32 overlay offset } little endian */
    int nobj, nlinks, npal;
    int reg16;                           /* VDP register 16 the entry selects (plane size), -1 = leave it */
    int win_style;                       /* dialogue window style the entry sets ($7893 through records 5 / 6 / 7: 0, 1, 2+ capped at 2), -1 = unchanged */
    int reg16_inh;                      /* what the entry inherits from the scene before it (viewer only), -1 = nothing */
    const uint8_t *objs;                 /* nobj x 14 bytes { u8 slot, u8 flags, u16 x, u16 y, u32 base, u32 script } */
    const uint8_t *links;                /* nlinks x { u8 parent, u8 child } */
    const uint8_t *pals;                 /* npal x u32 address of a palette-queue payload */
} SgpEntry;

int sgp_load(Sgp *p, const char *path); /* 0 on success */
void sgp_free(Sgp *p);
int sgp_entry(const Sgp *p, int index, SgpEntry *e);
const uint8_t *sgp_overlay(const Sgp *p);   /* the overlay bytes (address $28000 = byte 0) */
/* Reset the VDP and replay entry `index`: decode every upload into VRAM, load CRAM. Returns the number of chunks that failed to decode (-1: bad entry). */
int sgp_build(const Sgp *p, int index, Vdp *v);

#endif
