#include <stdio.h>
#include <string.h>
#include <pspiofilemgr.h>
#include "save.h"
#include "game.h"

#define SAVE_DIR "ms0:/PSP/GAME/SnatcherPSP/saves"
#define SAVE_MAGIC 0x56534E53u        /* "SNSV" */
#define SAVE_VERSION 1u

static void slot_path(char *out, size_t n, int slot)
{
    if (slot == 0) snprintf(out, n, SAVE_DIR "/quick.sav");
    else snprintf(out, n, SAVE_DIR "/slot%d.sav", slot);
}

int save_write_x(int slot, const SaveFile *s, const void *extra, size_t extra_len)
{
    if (slot < 0 || slot > SAVE_SLOTS) return -1;
    sceIoMkdir(SAVE_DIR, 0777);
    SaveFile tmp = *s;
    tmp.magic = SAVE_MAGIC;
    tmp.version = SAVE_VERSION;
    char path[200], part[210];
    slot_path(path, sizeof path, slot);
    snprintf(part, sizeof part, "%s.tmp", path);               /* write beside, then rename: a failed save never destroys the old one */
    FILE *f = fopen(part, "wb");
    if (!f) return -2;
    size_t w = fwrite(&tmp, 1, sizeof tmp, f);
    if (extra && extra_len) w += fwrite(extra, 1, extra_len, f);
    int ok = fclose(f) == 0 && w == sizeof tmp + (extra ? extra_len : 0);
    if (!ok) { sceIoRemove(part); return -3; }
    sceIoRemove(path);
    return sceIoRename(part, path) < 0 ? -4 : 0;
}

int save_write(int slot, const SaveFile *s) { return save_write_x(slot, s, NULL, 0); }

int save_read_x(int slot, SaveFile *s, void *extra, size_t extra_len)
{
    if (slot < 0 || slot > SAVE_SLOTS) return -1;
    char path[200];
    slot_path(path, sizeof path, slot);
    FILE *f = fopen(path, "rb");
    if (!f) return -2;
    size_t r = fread(s, 1, sizeof *s, f);
    if (extra && extra_len) {
        size_t e = fread(extra, 1, extra_len, f);
        if (e != extra_len) memset(extra, 0, extra_len);
    }
    fclose(f);
    if (r != sizeof *s || s->magic != SAVE_MAGIC || s->version != SAVE_VERSION) return -3;
    return 0;
}

int save_read(int slot, SaveFile *s) { return save_read_x(slot, s, NULL, 0); }

int save_exists(int slot)
{
    SaveFile s;
    return save_read(slot, &s) == 0;
}

int save_any(void)
{
    for (int i = 0; i <= SAVE_SLOTS; i++) if (save_exists(i)) return 1;
    return 0;
}
