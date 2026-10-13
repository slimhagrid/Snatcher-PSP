/* Snatcher PSP - M3 asset viewer: the converted scene packs (data/gfx/*.sgp) drawn the way the Mega Drive VDP would show them.
 *
 *   L / R           previous / next pack (DATA_xx)          UP / DOWN   previous / next scene entry (hold repeats)
 *   LEFT / RIGHT    -10 / +10 entries                      CROSS       picture <-> tile sheet (VRAM as 8x8 tiles)
 *   SQUARE          scale: 4:3 (the TV shape) / pixel aspect / 1:1 / stretch          CIRCLE   smooth / sharp filter
 *   TRIANGLE        layers: A+B+sprites / A+B / A / B / sprites (tile sheet: palette line)
 *   START           pause / play the animation             SELECT      restart the entry
 *   tile sheet: UP / DOWN scroll a row, LEFT / RIGHT a page
 *   HOME exits.
 *
 * Data lives on the memory stick like a normal PSP game:  ms0:/PSP/GAME/SnatcherPSP/data/gfx/*.sgp   (tools/gfxpack.py)
 *
 * Self-test: if data/auto exists the viewer decodes every entry that has a picture (plane name tables), draws it 1:1 in the top-left
 * corner, reads the frame buffer back and writes data/out/<pack>_<entry>.rgb (256x224x3); every entry is also run through
 * the scene engine (uploads one per frame, palette queue / fades, objects, sprites, scroll) at animation steps 12, 40 and 120 and written again as
 * <pack>_<entry>_f12 / _f40 / _f120.rgb. Then data/out/done.txt and exit.
 * tools/sgp_check.py compares those pixels with the renderer the PC converter uses.
 */
#include <pspkernel.h>
#include <pspdebug.h>
#include <pspctrl.h>
#include <pspdisplay.h>
#include <pspgu.h>
#include <pspge.h>
#include <pspiofilemgr.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#include <psppower.h>

#include "anim.h"
#include "game.h"
#include "gfx.h"
#include "sgp.h"
#include "vdp.h"

PSP_MODULE_INFO("SnatcherPSP", 0, 1, 0);
PSP_MAIN_THREAD_ATTR(PSP_THREAD_ATTR_USER);
PSP_HEAP_SIZE_KB(-1024);

#define BASE "ms0:/PSP/GAME/SnatcherPSP/data"
#define GFXDIR BASE "/gfx"
#define OUTDIR BASE "/out"
#define AUTOFILE BASE "/auto"

#define MAX_PACKS 96

static int exit_cb(int a1, int a2, void *c) { (void)a1; (void)a2; (void)c; sceKernelExitGame(); return 0; }
static int cb_thread(SceSize args, void *argp)
{
    (void)args; (void)argp;
    sceKernelRegisterExitCallback(sceKernelCreateCallback("exit", exit_cb, NULL));
    sceKernelSleepThreadCB();
    return 0;
}

/* ---- pack list -------------------------------------------------------------------------------------------------------------- */
static char names[MAX_PACKS][32];
static int npacks;

static int cmp_names(const void *a, const void *b) { return strcmp((const char *)a, (const char *)b); }

static void scan(void)
{
    npacks = 0;
    SceUID d = sceIoDopen(GFXDIR);
    if (d < 0) return;
    SceIoDirent e;
    memset(&e, 0, sizeof e);
    while (sceIoDread(d, &e) > 0 && npacks < MAX_PACKS) {
        size_t n = strlen(e.d_name);
        if (n > 4 && n < sizeof names[0] && strcasecmp(e.d_name + n - 4, ".sgp") == 0)   /* FAT is case-insensitive: PPSSPP may report .SGP */
            strcpy(names[npacks++], e.d_name);
        memset(&e, 0, sizeof e);
    }
    sceIoDclose(d);
    qsort(names, (size_t)npacks, sizeof names[0], cmp_names);
}

/* ---- self-test ---------------------------------------------------------------------------------------------------------------- */
static Vdp vdp;
static Scene scene;

static const int AUTO_FRAMES[3] = { 12, 40, 120 };      /* animation steps at which the self-test renders an entry (after the uploads, mid fade, late) */

static void auto_test(void)
{
    sceIoMkdir(OUTDIR, 0777);
    int want_vm = 0;
    SceUID vmf = sceIoOpen(BASE "/auto_vm", PSP_O_RDONLY, 0);
    if (vmf >= 0) { sceIoClose(vmf); want_vm = 1; }
    int files = 0, shots = 0, bad_chunks = 0, bad_files = 0;
    for (int i = 0; i < npacks; i++) {
        Sgp p;
        char path[160];
        snprintf(path, sizeof path, GFXDIR "/%s", names[i]);
        if (sgp_load(&p, path) != 0) { bad_files++; continue; }
        files++;
        for (unsigned e = 0; e < p.nentries; e++) {
            SgpEntry se;
            if (sgp_entry(&p, (int)e, &se) != 0 || !se.has_map) continue;
            bad_chunks += sgp_build(&p, (int)e, &vdp) > 0;
            memset(texbuf, 0, sizeof texbuf);
            vdp_render(&vdp, texbuf, VDP_A | VDP_B);
            draw_tex(256, 224, 0, 0, 256, 224, 0);
            snprintf(path, sizeof path, OUTDIR "/%.*s_%u.rgb", (int)strlen(names[i]) - 4, names[i], e);
            dump_view(path, 256, 224);
            swap();
            shots++;
            /* the same entry through the scene engine: uploads one per frame, palette queue / fades, objects, sprites and scroll */
            scene_init(&scene, &p, (int)e, &vdp, 0, 3);
            int steps = 0;
            for (int k = 0; k < 3; k++) {
                while (steps < AUTO_FRAMES[k]) { scene_step(&scene, &vdp); steps++; }
                int nsp = scene_apply(&scene, &vdp);
                if (want_vm && k == 1) {         /* data/auto_vm: the sprite table, scroll and CRAM at step 40 as text (compared by tools/sgp_check.py vm) */
                    static char line[2400];
                    int n = snprintf(line, sizeof line, "%d %d %d %d ", scene.hs[0], scene.hs[1], scene.vs[0], scene.vs[1]);
                    for (int c = 0; c < 128; c++) n += snprintf(line + n, sizeof line - (unsigned)n, "%02x", vdp.cram[c]);
                    for (int s = 0; s < nsp && n < 2300; s++) {
                        const uint8_t *q = vdp.vram + 0xFE00 + 8 * s;
                        n += snprintf(line + n, sizeof line - (unsigned)n, " %02x%02x%02x%02x%02x%02x%02x%02x", q[0], q[1], q[2], q[3], q[4], q[5], q[6], q[7]);
                    }
                    line[n++] = 0x0a;
                    line[n] = 0;
                    snprintf(path, sizeof path, OUTDIR "/%.*s_%u_vm.txt", (int)strlen(names[i]) - 4, names[i], e);
                    SceUID vf = sceIoOpen(path, PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0777);
                    if (vf >= 0) { sceIoWrite(vf, line, (unsigned)n); sceIoClose(vf); }
                }
                memset(texbuf, 0, sizeof texbuf);
                vdp_render(&vdp, texbuf, VDP_A | VDP_B | VDP_S);
                draw_tex(256, 224, 0, 0, 256, 224, 0);
                snprintf(path, sizeof path, OUTDIR "/%.*s_%u_f%d.rgb", (int)strlen(names[i]) - 4, names[i], e, AUTO_FRAMES[k]);
                dump_view(path, 256, 224);
                swap();
                shots++;
            }
            bad_chunks += scene.bad_uploads > 0;
        }
        sgp_free(&p);
    }
    char msg[160];
    snprintf(msg, sizeof msg, "files %d shots %d entries_with_bad_chunks %d unreadable_files %d\n", files, shots, bad_chunks, bad_files);
    note(OUTDIR "/done.txt", msg);
}

/* ---- the game ---------------------------------------------------------------------------------------------------------------- */
static int file_exists(const char *path)
{
    SceUID f = sceIoOpen(path, PSP_O_RDONLY, 0);
    if (f < 0) return 0;
    sceIoClose(f);
    return 1;
}

static void game_loop(void)
{
    scePowerSetClockFrequency(333, 333, 166);
    int err = game_init();
    int scale = 0, linear = 0, hold_sel = 0;
    unsigned prev = 0;
    /* data/auto_game: "<frames> <dump every> <press every>" - headless run that dumps frames for tools/game_check.py */
    int debug_text = file_exists(BASE "/debug");
    int auto_frames = 0, dump_every = 0, press_every = 0, turbo = 1;      /* turbo: game frames per display frame (data/walk runs: unattended playthrough) */
    {
        char buf[64] = "";
        SceUID af = sceIoOpen(BASE "/auto_game", PSP_O_RDONLY, 0);
        if (af >= 0) {
            int n = sceIoRead(af, buf, sizeof buf - 1);
            sceIoClose(af);
            buf[n > 0 ? n : 0] = 0;
            if (sscanf(buf, "%d %d %d %d", &auto_frames, &dump_every, &press_every, &turbo) < 1) auto_frames = 0;
            if (turbo < 1) turbo = 1;
            sceIoMkdir(OUTDIR, 0777);
        }
    }
    /* perf.txt (written next to data/ every 600 display frames): where the time goes on the real PSP; "late" counts display frames that missed a vblank */
    unsigned long long t_work = 0, t_logic = 0, t_max = 0, t_rend = 0;
    unsigned late = 0, perf_n = 0;
    int vc_prev = sceDisplayGetVcount();
    for (int frame = 0;; frame++) {
        SceCtrlData pad;
        sceCtrlPeekBufferPositive(&pad, 1);
        unsigned b = pad.Buttons;
        unsigned long long t0 = sceKernelGetSystemTimeWide(), t1 = t0, t2 = t0;
        if (auto_frames && press_every) {              /* CROSS every press_every frames; every third round also DOWN a few times first (explores other menu entries) */
            int ph = (frame + press_every - 150) % press_every, rd = (frame + press_every - 150) / press_every;      /* the first press comes at frame 150 */
            b = ph < 3 ? PSP_CTRL_CROSS : 0;
            if (ph >= 10 && ph < 13 && rd % 3 == 1) b = PSP_CTRL_DOWN;
            if (ph >= 20 && ph < 23 && rd % 5 == 2) b = PSP_CTRL_DOWN;
        }
        if (!err) {
            game_set_analog(pad.Lx, pad.Ly);
            int ff = !auto_frames && (b & PSP_CTRL_RTRIGGER);          /* R held: fast-forward (four game frames per display frame) */
            game_set_ff(ff);
            for (int k = 1; k < (ff ? 4 : turbo) && !game_walk_done(); k++) game_frame(b & ~(unsigned)PSP_CTRL_RTRIGGER);
            game_frame(b & ~(unsigned)PSP_CTRL_RTRIGGER);
            t1 = sceKernelGetSystemTimeWide();
            game_render();
            t2 = sceKernelGetSystemTimeWide();
        } else {
            memset(texbuf, 0, sizeof texbuf);
        }
        {                                                  /* SELECT (picture size) and L (smooth) act when released alone: with another button they are quick save / load modifiers */
            static int sel_down, l_down, sel_used, l_used;
            if (b & PSP_CTRL_SELECT) { if (!sel_down) { sel_down = 1; sel_used = 0; } if (b & ~(unsigned)PSP_CTRL_SELECT) sel_used = 1; }
            else if (sel_down) { sel_down = 0; if (!sel_used) scale = (scale + 1) & 3; }
            if (b & PSP_CTRL_LTRIGGER) { if (!l_down) { l_down = 1; l_used = 0; } if (b & ~(unsigned)PSP_CTRL_LTRIGGER) l_used = 1; }
            else if (l_down) { l_down = 0; if (!l_used) linear ^= 1; }
        }
        prev = b;
        (void)hold_sel;
        int dx, dy, dw, dh;
        dest_rect(scale, 256, 224, &dx, &dy, &dw, &dh);
        draw_tex(256, 224, dx, dy, dw, dh, linear);
        if (auto_frames && dump_every && frame % dump_every == dump_every - 1) {
            char path[96];
            draw_tex(256, 224, 0, 0, 256, 224, 0);
            snprintf(path, sizeof path, OUTDIR "/game_%05d.rgb", frame + 1);
            dump_view(path, 256, 224);
        }
        pspDebugScreenSetOffset((int)draw_off);
        pspDebugScreenEnableBackColor(0);
        pspDebugScreenSetTextColor(0xFFFFFFFF);
        pspDebugScreenSetXY(0, 0);
        if (err) pspDebugScreenPrintf("SNATCHER: cannot start (error %d): run tools/gamedata.py and tools/gfxpack.py, then tools/build.sh\n", err);
        else if (!auto_frames && debug_text) pspDebugScreenPrintf("f%d %s", game_frames(), game_status());      /* data/debug: frame counter and engine status in the corner */
        swap();
        {
            unsigned long long tw = sceKernelGetSystemTimeWide() - t0;
            t_work += tw; t_logic += t1 - t0; t_rend += t2 - t1; if (tw > t_max) t_max = tw;
        }
        sceDisplayWaitVblankStart();
        {
            int vc = sceDisplayGetVcount();
            if (vc - vc_prev > 1) late++;
            vc_prev = vc;
            if (++perf_n == 300) {                           /* timings are the PSP's own clock (in PPSSPP: emulated time), so they say what a real PSP would do */
                char msg[240];
                snprintf(msg, sizeof msg, "300 display frames: logic %.2f ms, game_render %.2f ms, draw+swap %.2f ms, max frame %.2f ms (budget 16.67), late frames %u, game frame %d\n",
                         (double)t_logic / 300000.0, (double)t_rend / 300000.0, (double)(t_work - t_logic - t_rend) / 300000.0, (double)t_max / 1000.0, late, game_frames());
                note(auto_frames ? OUTDIR "/perf.txt" : "ms0:/PSP/GAME/SnatcherPSP/perf.txt", msg);
                perf_n = 0; t_work = t_logic = t_max = t_rend = 0; late = 0;
            }
        }
        if (auto_frames && (frame + 1 >= auto_frames || game_walk_done())) {
            char rep[512];
            game_report(rep, sizeof rep);
            note(OUTDIR "/game_done.txt", rep);
            sceKernelExitGame();
        }
    }
}

/* ---- viewer ------------------------------------------------------------------------------------------------------------------- */
static int pad_edge(unsigned now, unsigned *prev, unsigned mask) { return (now & mask) && !(*prev & mask); }

int main(void)
{
    int th = sceKernelCreateThread("update_thread", cb_thread, 0x11, 0xFA0, 0, NULL);
    if (th >= 0) sceKernelStartThread((SceUID)th, 0, NULL);
    pspDebugScreenInit();
    gu_setup();
    sceCtrlSetSamplingCycle(0);
    sceCtrlSetSamplingMode(PSP_CTRL_MODE_ANALOG);
    scan();

    SceUID f = sceIoOpen(AUTOFILE, PSP_O_RDONLY, 0);
    if (f >= 0) {
        sceIoClose(f);
        auto_test();
        sceKernelExitGame();
        return 0;
    }

    if (file_exists(BASE "/script/SP06.BIN") && !file_exists(BASE "/viewer")) {      /* the game; data/viewer selects the asset viewer */
        game_loop();
        return 0;
    }
    scePowerSetClockFrequency(333, 333, 166);
    Sgp pack;
    memset(&pack, 0, sizeof pack);
    static const int LAYER_SETS[5] = { VDP_A | VDP_B | VDP_S, VDP_A | VDP_B, VDP_A, VDP_B, VDP_S };
    static const char *const LAYER_NAME[5] = { "A+B+sprites", "A+B", "A", "B", "sprites" };
    int cur = 0, entry = 0, loaded = -1;
    int tiles = 0, tile_row = 0, tile_line = 0, scale = 0, linear = 0, layer_set = 0, paused = 0, preroll = 0;
    {                                            /* data/start.txt: "<pack> <entry> <tiles 0/1> <scale 0-3> <tile row> <frames to run first>" (screenshots) */
        char buf[96] = "", pk[32] = "";
        int en = 0, ti = 0, sc = 0, tr = 0, pr = 0;
        SceUID sf = sceIoOpen(BASE "/start.txt", PSP_O_RDONLY, 0);
        if (sf >= 0) {
            int n = sceIoRead(sf, buf, sizeof buf - 1);
            sceIoClose(sf);
            buf[n > 0 ? n : 0] = 0;
            if (sscanf(buf, "%31s %d %d %d %d %d", pk, &en, &ti, &sc, &tr, &pr) >= 1)
                for (int i = 0; i < npacks; i++)
                    if (strncasecmp(names[i], pk, strlen(pk)) == 0) { cur = i; entry = en; tiles = ti; scale = sc & 3; tile_row = tr; preroll = pr; }
        }
    }
    int rebuild = 1, bad = 0, w = 256, h = 224, nspr = 0;
    unsigned prev = 0;
    int hold = 0;

    for (;;) {
        SceCtrlData pad;
        sceCtrlPeekBufferPositive(&pad, 1);
        unsigned b = pad.Buttons;

        int step = 0;                            /* entry movement, with key repeat */
        if (b & (PSP_CTRL_UP | PSP_CTRL_DOWN | PSP_CTRL_LEFT | PSP_CTRL_RIGHT)) {
            hold++;
            if (hold == 1 || (hold > 20 && hold % 4 == 0)) {
                if (b & PSP_CTRL_UP) step = -1;
                if (b & PSP_CTRL_DOWN) step = 1;
                if (b & PSP_CTRL_LEFT) step = tiles ? -28 : -10;
                if (b & PSP_CTRL_RIGHT) step = tiles ? 28 : 10;
            }
        } else {
            hold = 0;
        }
        if (step) {
            if (tiles) {
                tile_row += step;
                if (tile_row < 0) tile_row = 0;
                if (tile_row > 64 - 28) tile_row = 64 - 28;
            } else {
                entry += step;
                rebuild = 1;
            }
        }
        if (pad_edge(b, &prev, PSP_CTRL_LTRIGGER) && npacks) { cur = (cur + npacks - 1) % npacks; entry = 0; }
        if (pad_edge(b, &prev, PSP_CTRL_RTRIGGER) && npacks) { cur = (cur + 1) % npacks; entry = 0; }
        if (pad_edge(b, &prev, PSP_CTRL_CROSS)) tiles ^= 1;
        if (pad_edge(b, &prev, PSP_CTRL_SQUARE)) scale = (scale + 1) & 3;
        if (pad_edge(b, &prev, PSP_CTRL_CIRCLE)) linear ^= 1;
        if (pad_edge(b, &prev, PSP_CTRL_TRIANGLE)) { if (tiles) tile_line = (tile_line + 1) & 3; else layer_set = (layer_set + 1) % 5; }
        if (pad_edge(b, &prev, PSP_CTRL_START)) paused ^= 1;
        if (pad_edge(b, &prev, PSP_CTRL_SELECT)) rebuild = 1;
        prev = b;

        if (npacks && loaded != cur) {
            sgp_free(&pack);
            char path[160];
            snprintf(path, sizeof path, GFXDIR "/%s", names[cur]);
            if (sgp_load(&pack, path) != 0) memset(&pack, 0, sizeof pack);
            loaded = cur;
            rebuild = 1;
        }
        if (pack.nentries) {
            if (entry < 0) entry = (int)pack.nentries - 1;
            if (entry >= (int)pack.nentries) entry = 0;
        }

        SgpEntry se;
        memset(&se, 0, sizeof se);
        if (pack.nentries) sgp_entry(&pack, entry, &se);
        int show_tiles = tiles || (pack.nentries && !se.has_map && !se.nobj);
        int redraw = 0;
        if (rebuild && pack.nentries) {
            scene_init(&scene, &pack, entry, &vdp, 0, 3);
            for (int f = 0; f < preroll; f++) scene_step(&scene, &vdp);
            preroll = 0;
            bad = 0;
            nspr = scene_apply(&scene, &vdp);
            rebuild = 0;
            redraw = 1;
        } else if (pack.nentries && !paused && !show_tiles) {
            scene_step(&scene, &vdp);
            nspr = scene_apply(&scene, &vdp);
            redraw = 1;
        }
        static int last_tiles = -1, last_row = -1, last_line = -1, last_layers = -1;
        if (last_tiles != show_tiles || last_row != tile_row || last_line != tile_line || last_layers != layer_set) redraw = 1;
        last_tiles = show_tiles; last_row = tile_row; last_line = tile_line; last_layers = layer_set;

        if (redraw && pack.nentries) {
            memset(texbuf, 0, sizeof texbuf);
            if (show_tiles) {
                vdp_tile_sheet(&vdp, texbuf, tile_row, tile_line);
                w = 256; h = 224;
            } else {
                vdp_render(&vdp, texbuf, LAYER_SETS[layer_set]);
                vdp_screen_size(&vdp, &w, &h);
            }
        }

        int dx, dy, dw, dh;
        dest_rect(show_tiles && scale == 0 ? 1 : scale, w, h, &dx, &dy, &dw, &dh);   /* the tile sheet keeps square pixels in the default mode */
        draw_tex(w, h, dx, dy, dw, dh, linear);

        pspDebugScreenSetOffset((int)draw_off);
        pspDebugScreenEnableBackColor(0);
        pspDebugScreenSetTextColor(0xFFFFFFFF);
        if (!npacks) {
            pspDebugScreenSetXY(0, 0);
            pspDebugScreenPrintf("SNATCHER viewer: no .sgp files in " GFXDIR "\n(run tools/gfxpack.py, then tools/build.sh)\n");
        } else {
            pspDebugScreenSetXY(0, 0);
            pspDebugScreenPrintf("%.*s [%d/%d] entry %d/%d  %s%s%s\n", (int)strlen(names[cur]) - 4, names[cur], cur + 1, npacks,
                                 entry, (int)pack.nentries - 1, se.has_pal == 1 ? "" : se.has_pal == 2 ? "pal: earlier entry" : "pal: grey", scene.bad_uploads > 0 ? "  DECODE ERROR" : "", "");
            if (show_tiles)
                pspDebugScreenPrintf("tiles row %d  palette line %d%s\n", tile_row, tile_line, se.has_map ? "" : "  (no name table)");
            else
                pspDebugScreenPrintf("%s %s  %s  obj %d spr %d  f%u%s\n", SCALE_NAME[scale], linear ? "smooth" : "sharp", LAYER_NAME[layer_set],
                                     se.nobj, nspr, scene.frame_no, paused ? " PAUSED" : "");
            pspDebugScreenSetXY(0, 32);
            pspDebugScreenPrintf("L/R pack  UP/DN entry  X tiles  [] scale  O smooth\n");
            pspDebugScreenPrintf("/\\ layers  START pause  SELECT restart");
        }
        swap();
        sceDisplayWaitVblankStart();
    }
    return 0;
}
