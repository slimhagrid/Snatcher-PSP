#ifndef SAVE_H
#define SAVE_H
#include <stddef.h>
#include <stdint.h>
#include "spvm.h"

/* Saved games: one file per slot on the Memory Stick (GAME_DATA/../saves/slotN.sav). The original keeps a snapshot in backup RAM ($14F12): the variable
 * table, where the script resumes, the history, the scene, the music and a few sub-CPU flags; the same set is written here. */
#define SAVE_SLOTS 4
#define SAVE_SYS_MAX 256

typedef struct {
    uint32_t magic, version;
    SpSnap snap;                            /* interpreter state at the SYS 1 call */
    int32_t pack_file, scene_entry;         /* the scene on screen: DATA_xx file index and entry */
    int32_t music, cd_track;                /* MUSIC id ($FF none) and the CD track playing (0 none) */
    int32_t voice_off, slot, statements;
    uint16_t nsys;                          /* the sub-CPU words scripts have poked (addresses / values), non-zero ones only */
    uint16_t sys_addr[SAVE_SYS_MAX], sys_val[SAVE_SYS_MAX];
} SaveFile;

/* slot 1 ... SAVE_SLOTS are the game's own saves; slot 0 is the quick save (a button, any time): quick.sav, the SaveFile followed by `extra` (the interpreter's file
 * stack, which a normal save does not need because it is taken at a script's top level). Returns 0 = ok. */
int save_write(int slot, const SaveFile *s);
int save_read(int slot, SaveFile *s);
int save_write_x(int slot, const SaveFile *s, const void *extra, size_t extra_len);
int save_read_x(int slot, SaveFile *s, void *extra, size_t extra_len);
int save_exists(int slot);
int save_any(void);

#endif
