/* Game engine MVP (M5): the original script interpreter drives the scene engine. See NOTES.md ("Engine").
 *
 * One statement of the script at a time: spvm_run_statement queues scene commands (the words the original dispatcher $FFC4 executes); this file
 * executes them one after the other, a few of them over several frames (waits, the dialogue window), then asks the interpreter whether the
 * statement offers choices (the command menu) or is complete. The scene itself (VRAM, palette queue, objects) is anim.c / vdp.c. */
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <pspctrl.h>

#include "anim.h"
#include "fx.h"
#include "game.h"
#include "save.h"
#include "gun.h"
#include "audio.h"
#include "gfx.h"
#include "sgp.h"
#include "spvm.h"
#include "text.h"
#include "vdp.h"

#define TEXT_BASE 0x3800                    /* the text area of a script file: $1E000 in the original's memory */
#define MAX_GLYPHS 480
#define NFILES 97

enum { PH_RUN, PH_CMDS, PH_MENU, PH_END, PH_TITLE, PH_OPTIONS, PH_CINE, PH_BOOT, PH_LOAD, PH_ENDING };

typedef struct { int16_t x, y; uint8_t code, color; } Glyph;

typedef struct {
    int active, speaker;
    const uint8_t *src;                     /* the raw string (bytes up to $FF) */
    int pos, cx, cy, color, delay, timer;
    const char *ins;                        /* characters being inserted in place of a button glyph ({btn:EC} -> SQUARE) */
    int mode;                               /* 0 typing, 1 waiting for a key (page / end) */
    int page_break;                         /* the wait is a page break ($F6), not the end of the line */
    Glyph g[MAX_GLYPHS];
    int ng, shown;
} Window;

typedef struct {
    SpVm vm;
    Vdp vdp;
    Scene scene;
    Sgp pack;
    Sgp items;                              /* ITEMS.sgp: the item pictures that live in the sub program (queue command $15) */
    int pack_file;
    int phase;
    uint16_t cmd[SP_QMAX];
    int ncmd, ip;
    int wait;                               /* frames still to wait */
    int sub;                                /* per command state */
    Window win;
    int menu_sel, menu_n;
    unsigned prev;
    unsigned pressed;
    int frames;
    int hs_dummy;
    uint8_t *spfile[39];
    uint32_t splen[39];
    char names[NFILES][20];
    int nnames;
    char speakers[64][20];
    int nspeakers;
    char status[160];
    int unknown_cmds;
    int started;                            /* the new game has begun (the interpreter is initialised) */
    unsigned buttons;                       /* the PSP buttons held this frame */
    int an_x, an_y;                         /* analog nub 0-255 */
    int aim_x, aim_y;                       /* the crosshair (Justifier mode): screen x 0-255, picture row 0-127 */
    int gun_frame_no;                       /* frames of the running stage (test autoplayer) */
    int gun_on;                             /* a shooting stage is running */
    int opt_aim;                            /* CONTROLS: 1 = aim the shooting stages with the analog nub (Justifier mode of the original), 0 = D-pad */
    int opt_sel, opt_sound;                 /* options window: selected row, sound mode (0 stereo, 1 mono) */
    int opt_mix;                            /* AUDIO MIX preset: 0 balanced (music down), 1 original levels, 2 music low */
    int cd_on;                              /* the CD clock runs (the cinematic): cd_frames in 1/75 s */
    unsigned cd_frames, cd_acc;
    int cine_idx, cine_n;                   /* opening cinematic: next timeline record, record count */
    int cine_part;                          /* 1 = DATA_D1 (CD track 3), 2 = DATA_D0 (track 5, then 4) */
    uint32_t cine_table, cine_base;         /* the timeline table (records of 6 bytes) and the address its stub offsets count from */
    int cine_off;                           /* where a record's stub offset sits relative to its time word (-2: the word before it) */
    uint32_t cine_helper;                   /* address of the overlay's "scene change + run entry d0" routine the timeline stubs branch to ($29412 in DATA_D1, $292C8 in DATA_Y16) */
    int end_idx, end_wait, end_started;     /* the ending (DATA_Y16): next timeline record, frame counter ($784E), the CD track has been started */
    unsigned end_t;                         /* frames since the current record's wait began (tests without audio use it as the track clock) */
    int cine_done;
    int title_t;                            /* frames since the title appeared */
    uint32_t unk_mask;                      /* bit n: command n was met and not handled */
    int voice_off;                          /* SYS 7: PCM sounds (command $0C) disabled */
    uint8_t *mov;                           /* boot.mov: the original's start-up screens as a VDP movie (tools/bootmovie.py) */
    size_t mov_len, mov_pos;
    unsigned mov_frames, mov_frame;
    int checkpoint, gun_skipped;            /* SYS 1: last checkpoint requested; shooting / investigation segments (M8) passed over */
    uint8_t sysram[0x10000];                /* the sub CPU's low RAM (big endian): the words scripts peek / poke (SYS 5 / 6) and the shooting stages' variables */
    int statements, menus;
    int ff;                                 /* the R trigger is held: fast-forward (main.c runs extra frames; voice waits are cut) */
    int scene_entry, music_id, cd_track;    /* what a save must restore: the entry on screen ($12), MUSIC id, CD track */
    int title_sel, title_saves;             /* title screen: 0 NEW GAME, 1 CONTINUE (offered when a save exists) */
    int load_sel, load_msg;                 /* slot list of CONTINUE: selected row (0-3 the game's slots, 4 the quick save), frames left of an error message */
    SpSnap pre;                             /* the interpreter state before the statement now being shown: what a quick save stores (re-running it re-shows the line) */
    SpLst pre_filestk;
    int have_pre;
    int toast;                              /* frames left of the on-screen message (QUICK SAVED ...) */
    char toast_msg[28];
} Game;

static Game G;
/* data/audio_test: lines "FRAME KIND ID" (KIND m music, s sfx, v voice, p pcm, c cd track) executed at that frame: headless audio tests */
static struct { int frame; char kind; int id; } at_ev[32];
static int at_n;

static void audio_test_load(void)
{
    FILE *f = fopen(GAME_DATA "/audio_test", "rb");
    if (!f) return;
    char line[64];
    while (at_n < 32 && fgets(line, sizeof line, f)) {
        int fr, id;
        char k;
        if (sscanf(line, "%d %c %i", &fr, &k, &id) == 3) { at_ev[at_n].frame = fr; at_ev[at_n].kind = k; at_ev[at_n].id = id; at_n++; }
    }
    fclose(f);
}

static void audio_test_run(int frame)
{
    for (int i = 0; i < at_n; i++) {
        if (at_ev[i].frame != frame) continue;
        switch (at_ev[i].kind) {
        case 'm': audio_music(at_ev[i].id); break;
        case 's': audio_sfx(at_ev[i].id); break;
        case 'v': audio_voice(at_ev[i].id); break;
        case 'p': audio_pcm(at_ev[i].id); break;
        case 'c': audio_cd_play(at_ev[i].id); break;
        }
    }
}

static int item_test[2] = { -1, 0 };                         /* data/item_test "entry pos": shows an item picture at frame 100 (test) */

/* ---------------------------------------------------------------- files */
static const uint8_t *sp_getfile(void *ud, int idx, uint32_t *len)
{
    (void)ud;
    int n = idx - 57;
    if (n < 0 || n >= 39) return NULL;
    if (!G.spfile[n]) {
        char path[160];
        snprintf(path, sizeof path, GAME_DATA "/script/SP%02d.BIN", n);
        FILE *f = fopen(path, "rb");
        if (!f) return NULL;
        fseek(f, 0, SEEK_END);
        long sz = ftell(f);
        fseek(f, 0, SEEK_SET);
        G.spfile[n] = malloc((size_t)sz);
        if (!G.spfile[n] || fread(G.spfile[n], 1, (size_t)sz, f) != (size_t)sz) { fclose(f); free(G.spfile[n]); G.spfile[n] = NULL; return NULL; }
        fclose(f);
        G.splen[n] = (uint32_t)sz;
    }
    *len = G.splen[n];
    return G.spfile[n];
}

static void load_names(void)
{
    FILE *f = fopen(GAME_DATA "/files.txt", "r");
    G.nnames = 0;
    if (!f) return;
    char line[64];
    while (G.nnames < NFILES && fgets(line, sizeof line, f)) {
        size_t n = strcspn(line, "\r\n");
        line[n] = 0;
        strncpy(G.names[G.nnames], line, sizeof G.names[0] - 1);
        G.nnames++;
    }
    fclose(f);
}

static void load_speakers(void)
{
    FILE *f = fopen(GAME_DATA "/speakers.txt", "r");
    G.nspeakers = 0;
    if (!f) return;
    char line[64];
    while (G.nspeakers < 64 && fgets(line, sizeof line, f)) {
        size_t n = strcspn(line, "\r\n");
        line[n] = 0;
        strncpy(G.speakers[G.nspeakers], line, sizeof G.speakers[0] - 1);
        G.nspeakers++;
    }
    fclose(f);
}

static int load_pack(int file)
{
    if (file == G.pack_file) return 0;
    if (file < 0 || file >= G.nnames) return -1;
    char path[160];
    snprintf(path, sizeof path, GAME_DATA "/gfx/%.*s.sgp", (int)strlen(G.names[file]) - 4, G.names[file]);
    Sgp p;
    if (sgp_load(&p, path) != 0) return -1;
    sgp_free(&G.pack);
    G.pack = p;
    G.pack_file = file;
    return 0;
}

/* ---------------------------------------------------------------- the dialogue window */
/* Measured on the original (oracle with the horizontal interrupts played, tools/hintview.py): the text window is the 256x64 stretch below the picture,
 * starting at scanline 144; the speaker's name sits at (16, 0), the text lines at x = 24 (terminal: 40) from y = 9 in steps of 9; colours come from
 * palette line 0: 1 white, 2 cyan, 3 pink, 4 yellow, 5 blue, 6 green. */
#define WIN_Y 144
#define WIN_TEXT_Y 9
#define WIN_LINE 9
static const uint32_t WIN_COLORS[8] = { 0xFFFCFCFC, 0xFFFCFCFC, 0xFFFCFC00, 0xFF906CFC, 0xFF00FCFC, 0xFFFC4824, 0xFF48FC00, 0xFFFCFCFC };

static void win_close(void) { G.win.active = 0; G.win.ng = 0; G.win.shown = 0; }

static int win_x0(int speaker) { return speaker == 1 ? 40 : 24; }

static void win_open(int speaker, uint32_t off)
{
    memset(&G.win, 0, sizeof G.win);
    vdp_window_init(&G.vdp);                              /* $13D4E: text canvas, solid tile, as the original does whenever a line opens */
    G.win.active = 1;
    G.win.speaker = speaker;
    G.win.src = G.vm.d + TEXT_BASE + off;
    G.win.delay = 1;
    G.win.color = 1;
    G.win.cx = win_x0(speaker);
    G.win.cy = WIN_TEXT_Y;
}

/* advance the typewriter by one character; returns 1 when the text is complete */
static int win_next_char(void)
{
    Window *w = &G.win;
    for (;;) {
        unsigned c;
        if (w->ins && *w->ins) {
            c = (unsigned char)*w->ins++;
        } else {
            w->ins = 0;
            c = w->src[w->pos];
            if (w->src + w->pos >= G.vm.d + G.vm.dlen) return 1;
            w->pos++;
            if (c == 0xFF) { w->mode = 1; w->page_break = 0; return 1; }
            if (c == 0xF2) { w->cx = win_x0(w->speaker); w->cy += WIN_LINE; continue; }
            if (c == 0xF6) { w->mode = 1; w->page_break = 1; return 0; }
            if (c == 0xF4) continue;
            if (c == 0xF9) { w->color = 1; continue; }
            if (c == 0xFA) { w->color = 2; continue; }
            if (c == 0xFB) { w->color = 3; continue; }
            if (c == 0xFC) { w->color = 4; continue; }
            if (c == 0xFE) { w->color = 6; continue; }
            if (c == 0xEC || c == 0xEE || c == 0xF0) {            /* the Mega-CD pad's A / B / C in the text: the PSP buttons that stand for them */
                w->ins = c == 0xEC ? "SQUARE" : c == 0xEE ? "CIRCLE" : "CROSS";
                continue;
            }
        }
        if (c < 0x20 || c > 0x7F) continue;
        if (w->ng < MAX_GLYPHS) {
            w->g[w->ng].x = (int16_t)w->cx;
            w->g[w->ng].y = (int16_t)w->cy;
            w->g[w->ng].code = (uint8_t)c;
            w->g[w->ng].color = (uint8_t)w->color;
            w->ng++;
        }
        w->cx += font_glyph_width((int)c);
        return 0;
    }
}

/* one frame of the window; returns 1 when the line has been read and the key pressed */
static int win_update(void)
{
    Window *w = &G.win;
    int fast = (G.prev & (PSP_CTRL_CROSS | PSP_CTRL_CIRCLE)) != 0;
    if (w->mode == 0) {
        if (w->timer > 0 && !fast) { w->timer--; return 0; }
        w->timer = w->delay;
        for (int n = fast ? 6 : 1; n > 0 && w->mode == 0; n--)          /* holding CROSS / CIRCLE types six characters a frame */
            if (win_next_char()) break;
        return 0;
    }
    if (G.pressed & (PSP_CTRL_CROSS | PSP_CTRL_CIRCLE | PSP_CTRL_START)) {
        if (w->page_break) {                 /* next page: clear the window and go on typing */
            w->mode = 0; w->ng = 0; w->cx = win_x0(w->speaker); w->cy = WIN_TEXT_Y; w->page_break = 0;
            return 0;
        }
        return 1;
    }
    return 0;
}

/* the waiting icon (first and second frame of its spin, from the original's sprite) */
static const char *const ICON_A[12] = {
    "    WW   WC ", "    BWW WCB ", "     BWWBB  ", "      BCW   ", "     WWBCW  ", "    WWB BCW ",
    "   WWB   BCW", "   BCWB  WCB", "    BCWBWCB ", "     BCWCB  ", "      BCB   ", "       B    " };
static const char *const ICON_B[12] = {
    "      WB    ", "      WB    ", "      CB    ", "      CB    ", "      WB    ", "      WB    ",
    "      WB    ", "      WB    ", "      CB    ", "      CB    ", "      CB    ", "      BB    " };

static void draw_icon(uint32_t *tex, int x, int y, const char *const *rows)
{
    for (int j = 0; j < 12; j++)
        for (int i = 0; rows[j][i]; i++) {
            uint32_t c = 0;
            switch (rows[j][i]) { case 'W': c = 0xFFFCFCFC; break; case 'C': c = 0xFFFCFC00; break; case 'B': c = 0xFFFC4824; break; default: break; }
            if (c) rect_fill(tex, VDP_STRIDE, x + i, y + j, 1, 1, c);
        }
}

static void win_draw(uint32_t *tex)
{
    Window *w = &G.win;
    if (!w->active) return;
    if (w->speaker >= 2 && w->speaker - 2 < G.nspeakers) {
        const char *n = G.speakers[w->speaker - 2];
        int x = 16;
        for (; *n; n++) x += font_draw_glyph(tex, VDP_STRIDE, x, WIN_Y, (unsigned char)*n, WIN_COLORS[4]);
    }
    for (int i = 0; i < w->ng; i++)
        font_draw_glyph(tex, VDP_STRIDE, w->g[i].x, WIN_Y + w->g[i].y, w->g[i].code, WIN_COLORS[w->g[i].color & 7]);
    if (w->mode == 1) draw_icon(tex, 232, 193, (G.frames / 10) & 1 ? ICON_B : ICON_A);
}

/* ---------------------------------------------------------------- the command menu */
static const uint8_t *menu_text(int i)
{
    return G.vm.d + TEXT_BASE + G.vm.opts.a[i];
}

static void menu_draw(uint32_t *tex)
{
    int n = G.vm.opts.n;
    if (n <= 0) return;
    /* measured on the original: one entry per 9 pixel row from y = 144, text at x = 16, the selected row is a 224x9 blue bar with white text, the
     * others cyan. More than 7 entries: further columns (not yet seen in the original). */
    int rows = n > 7 ? 7 : n;
    int cw = n > 7 ? 112 : 224;
    for (int i = 0; i < n; i++) {
        int col = i / rows, row = i % rows;
        int x = 16 + col * cw, y = WIN_Y + 9 * row;
        const uint8_t *s = menu_text(i);
        uint32_t c = 0xFFFCFC00;                             /* cyan (ABGR) */
        if (i == G.menu_sel) {
            rect_fill(tex, VDP_STRIDE, x, y - 1, cw, 9, 0xFFFC4824);
            c = 0xFFFCFCFC;
        }
        for (int k = 0; s[k] != 0xFF && k < 40; k++) x += font_draw_glyph(tex, VDP_STRIDE, x, y, s[k], c);
    }
}

/* ---------------------------------------------------------------- command executor */
static void log_status(const char *fmt, int a, int b)
{
    snprintf(G.status, sizeof G.status, fmt, a, b);
}

/* executes the command at G.ip; returns 1 when it is complete */
static void save_game(int slot);

/* data/walk: "<max frames>" - unattended playthrough (tests, M9): presses CROSS / START all the time, answers every menu by cycling through its entries
 * (each visit of a menu picks the next entry, so investigation loops get exhausted), plays the shooting stages with the autoplayer, and logs to
 * data/out/walk.log the first visit of every script file / scene entry, a heartbeat, stalls and errors. */
static struct {
    int nquit;
    int start_file, forced[16], nforced, nforced_used;       /* data/walk "MAXFRAMES [START_FILE [CHOICE ...]]": the script file to start in and the first menu choices to take */
    int on, max_frames, done, nstall, last_stmt, last_frame, nfiles, nscenes, nstages;
    uint8_t file_bits[NFILES], scene_bits[NFILES][128], unk_logged[32];
    struct { uint32_t key, n, mask; } vis[1024];       /* per menu site: visits, entries already chosen since the last full round */
    uint32_t rng;
} W;

static void walk_log(const char *fmt, ...)
{
    FILE *f = fopen(GAME_DATA "/out/walk.log", "ab");
    if (!f) return;
    va_list ap;
    va_start(ap, fmt);
    vfprintf(f, fmt, ap);
    va_end(ap);
    fclose(f);
}

static void walk_state(const char *tag)
{
    walk_log("%s f=%d file=%d pc=%04x st=%d menus=%d pack=%d ent=%d files=%d scenes=%d stages=%d unk=%08x gun=%d\n", tag, G.frames, G.vm.cur_file, G.vm.pc, G.statements,
             G.menus, G.pack_file, G.scene_entry, W.nfiles, W.nscenes, W.nstages, (unsigned)G.unk_mask, G.gun_on);
}

static void walk_scene(int pack, int entry)
{
    if (!W.on || pack < 0 || pack >= NFILES || entry < 0 || entry >= 1024) return;
    if (!(W.scene_bits[pack][entry >> 3] & (1 << (entry & 7)))) { W.scene_bits[pack][entry >> 3] |= (uint8_t)(1 << (entry & 7)); W.nscenes++; }
}

static int walk_pick(int n)
{
    if (W.nforced_used < W.nforced) { int f = W.forced[W.nforced_used++]; return f < n ? f : 0; }      /* the scripted start of the run, e.g. chapter select: ACT3 > MEET JAMIE AGAIN */
    uint32_t key = ((uint32_t)G.vm.cur_file << 16) | G.vm.pc;
    for (int i = 0; i < G.vm.journal.n && i < 32; i++) key = (key ^ G.vm.journal.a[i]) * 16777619u + (uint32_t)i;      /* the menu level: the choices already made in this statement */
    unsigned h = (key * 2654435761u) >> 22;
    for (int i = 0; i < 1024; i++, h = (h + 1) & 1023)
        if (W.vis[h].key == key || W.vis[h].n == 0) {
            /* a random entry among those this site has not chosen yet (plain cycling is useless: a menu and its sub-menu advance in step and never meet every pair) */
            uint32_t all = n >= 32 ? 0xFFFFFFFFu : (1u << n) - 1;
            W.vis[h].key = key;
            W.vis[h].n++;
            if ((W.vis[h].mask & all) == all) W.vis[h].mask = 0;
            int free_n = 0;
            for (int k = 0; k < n && k < 32; k++) if (!(W.vis[h].mask & (1u << k))) free_n++;
            W.rng = W.rng * 1103515245u + 12345u;
            int pick = (int)((W.rng >> 16) % (unsigned)(free_n ? free_n : 1));
            for (int k = 0; k < n && k < 32; k++)
                if (!(W.vis[h].mask & (1u << k)) && pick-- == 0) { W.vis[h].mask |= 1u << k; return k; }
            return 0;
        }
    return 0;
}

static unsigned walk_buttons(void)
{
    int f = G.frames & 15;
    unsigned b = 0;
    if (f < 2) b |= PSP_CTRL_CROSS;
    if (f >= 8 && f < 10) b |= PSP_CTRL_START;
    return b;
}

static void walk_tick(void)
{
    if (G.vm.cur_file >= 0 && G.vm.cur_file < NFILES && !W.file_bits[G.vm.cur_file] && G.started) { W.file_bits[G.vm.cur_file] = 1; W.nfiles++; walk_state("file"); }
    if (G.frames % 3000 == 0) walk_state("beat");
    if (G.statements != W.last_stmt) { W.last_stmt = G.statements; W.last_frame = G.frames; }
    else if (G.phase == PH_ENDING) W.last_frame = G.frames;           /* the ending is a seven-minute timeline without script statements */
    else if (G.frames - W.last_frame > 6000) {                  /* no statement for 100 s: stuck in a wait or a stage */
        char s[24]; snprintf(s, sizeof s, "STALL cmd %02x", G.ip < G.ncmd ? G.cmd[G.ip] : 0xFFFF);
        walk_state(s);
        W.last_frame = G.frames;
        if (++W.nstall >= 5) W.done = 1;
    }
    if (G.vm.error) { walk_state("ERROR"); W.done = 1; }
    if (G.started && (G.phase == PH_TITLE || G.phase == PH_BOOT)) { walk_state("TITLE (game ended)"); W.done = 1; }
    if (W.max_frames && G.frames >= W.max_frames) W.done = 1;
}

/* data/gun_test: "FILE PC DATA_xx ENTRY" starts the game at that script statement with that scene, and an autoplayer draws the blaster and shoots (headless test of the stages) */
static int gt_file = -1, gt_pc, gt_entry;
static char gt_pack[24];
static int gt_auto;

/* the stage module's controller words from the PSP pad: logical pad bits 0-3 up / down / left / right, 4 B (circle), 5 C = fire (cross), 6 A = draw / holster
 * (square), 7 START; in aim mode (CONTROLS: nub) the nub moves the crosshair, whose position is the Justifier's $798A / $798B */
static GunInput gun_input(void)
{
    GunInput in;
    unsigned b = G.buttons, p = G.pressed;
    in.held = (uint8_t)(((b & PSP_CTRL_UP) ? 1 : 0) | ((b & PSP_CTRL_DOWN) ? 2 : 0) | ((b & PSP_CTRL_LEFT) ? 4 : 0) | ((b & PSP_CTRL_RIGHT) ? 8 : 0) |
                        ((b & PSP_CTRL_CIRCLE) ? 0x10 : 0) | ((b & PSP_CTRL_CROSS) ? 0x20 : 0) | ((b & PSP_CTRL_SQUARE) ? 0x40 : 0) | ((b & PSP_CTRL_START) ? 0x80 : 0));
    in.press = (uint8_t)(((p & PSP_CTRL_CIRCLE) ? 0x10 : 0) | ((p & PSP_CTRL_CROSS) ? 0x20 : 0) | ((p & PSP_CTRL_SQUARE) ? 0x40 : 0) | ((p & PSP_CTRL_START) ? 0x80 : 0));
    int dx = G.an_x - 128, dy = G.an_y - 128;
    if (G.opt_aim) {
        if (dx > 24 || dx < -24) G.aim_x += dx / 24;
        if (dy > 24 || dy < -24) G.aim_y += dy / 24;
        if (b & PSP_CTRL_LEFT) G.aim_x -= 3;
        if (b & PSP_CTRL_RIGHT) G.aim_x += 3;
        if (b & PSP_CTRL_UP) G.aim_y -= 3;
        if (b & PSP_CTRL_DOWN) G.aim_y += 3;
        if (G.aim_x < 32) G.aim_x = 32;
        if (G.aim_x > 223) G.aim_x = 223;
        if (G.aim_y < 0) G.aim_y = 0;
        if (G.aim_y > 127) G.aim_y = 127;
    } else {                                                  /* pad mode: the nub acts as the D-pad */
        if (dx < -48) in.held |= 4;
        if (dx > 48) in.held |= 8;
        if (dy < -48) in.held |= 1;
        if (dy > 48) in.held |= 2;
    }
    if (gt_auto || W.on) {                                    /* test: draw at stage frame 20, then fire every 6 frames at wandering aim positions */
        static unsigned lcg = 12345;
        G.gun_frame_no++;
        in.held = 0; in.press = 0;
        if (G.gun_frame_no == 20) in.press |= 0x40;
        if (G.gun_frame_no > 40 && (G.gun_frame_no % 6) == 0) in.press |= 0x20;
        if ((G.gun_frame_no % 15) == 0) { lcg = lcg * 1103515245u + 12345u; G.aim_x = 40 + (int)((lcg >> 16) % 170); lcg = lcg * 1103515245u + 12345u; G.aim_y = (int)((lcg >> 16) % 120); }
        if (!G.opt_aim) { lcg = lcg * 1103515245u + 12345u; if ((lcg >> 20) & 1) in.held |= (uint8_t)(1 << ((lcg >> 16) & 3)); }
    }
    in.gun_x = G.aim_x;
    in.gun_y = G.aim_y;
    return in;
}

static int exec_cmd(void)
{
    uint16_t *c = G.cmd + G.ip;
    switch (c[0]) {
    case 0x04: case 0x16: win_close(); return 1;
    case 0x0E: G.cd_track = c[1]; audio_cd_play(c[1]); return 1;               /* CDDA: MSCPLAY1 of track c[1] (played once) */
    case 0x07: G.music_id = c[1]; audio_music(c[1]); return 1;                  /* MUSIC id ($FF stops) */
    case 0x1C: audio_sfx(c[1]); return 1;                    /* SFX id on the second channel ($3D stops) */
    case 0x0D: audio_voice(c[1]); return 1;                  /* MSG: the voice clip of the message (the original draws no text for it) */
    case 0x0C:                                               /* PCM sound: skipped while voices are off or a sound is playing; $FF stops them */
        if (c[1] == 0xFF) audio_voice_stop();
        else if (!G.voice_off) audio_pcm(c[1]);
        return 1;
    case 0x08:                                               /* SAY speaker offset */
        if (G.sub == 0) { win_open(c[1], c[2]); G.sub = 1; }
        if (win_update()) { win_close(); G.sub = 0; return 1; }
        return 0;
    case 0x09:                                               /* object control */
        if (c[1] == 3) return scene_obj_wait(&G.scene, c[2]);
        scene_obj_ctl(&G.scene, c[1], c[2]);
        return 1;
    case 0x0A:                                               /* wait for the voice to end (3600 frames at most); without audio a short pause */
        if (G.ff) { audio_voice_stop(); G.sub = 0; return 1; }      /* fast-forward (R) cuts the voice */
        if (G.sub == 0) { G.wait = audio_ready() ? 3600 : 20; G.sub = 1; return 0; }
        if (--G.wait > 0 && (audio_ready() ? audio_voice_playing() : 1)) return 0;
        G.sub = 0;
        return 1;
    case 0x0B: return !audio_cd_playing();                   /* wait until the CD audio stopped */
    case 0x13:                                               /* wait for the music to end (2700 frames at most) */
        if (G.sub == 0) { G.wait = 2700; G.sub = 1; }
        if (--G.wait > 0 && audio_music_playing()) return 0;
        G.sub = 0;
        return 1;
    case 0x19:                                               /* wait for the second sound channel (600 frames at most) */
        if (G.sub == 0) { G.wait = 600; G.sub = 1; }
        if (--G.wait > 0 && audio_sfx_playing()) return 0;
        G.sub = 0;
        return 1;
    case 0x1B: {                                             /* SYS 13: wait until the CD clock reaches mm ss ff (BCD words) */
        uint32_t t = ((c[1] & 0xFFu) << 24) | ((c[2] & 0xFFu) << 16) | ((c[3] & 0xFFu) << 8);
        return G.scene.cd_time >= t;
    }
    case 0x15:                                               /* SYS 8: item picture: waits for running uploads, then shows entry c[1] at position c[2] */
        if (scene_busy(&G.scene)) return 0;
        if (G.items.nentries) scene_item(&G.scene, &G.items, c[1], c[2]);
        return 1;
    case 0x1D: G.voice_off = c[1]; return 1;                 /* SYS 7: the PCM sound command ($0C) is skipped while this is set */
    case 0x1E: G.checkpoint = c[1]; save_game(c[1]); return 1;   /* SYS 1: save to slot c[1] */
    case 0x21: return (G.pressed & PSP_CTRL_START) != 0;     /* SYS 2: wait for START */
    case 0x18: {                                             /* SYS 4 n: a shooting stage; the module runs once per frame until it clears $78AF */
        if (!G.gun_on) { gun_begin(&G.scene, G.sysram, G.vm.sys4); G.gun_on = 1; G.aim_x = 128; G.aim_y = 64; G.gun_frame_no = 0; W.nstages++; if (W.on) walk_state("stage"); }
        GunInput in = gun_input();
        if (gun_frame(&G.scene, G.sysram, &in, audio_voice_playing())) return 0;
        G.gun_on = 0;
        return 1;
    }
    case 0x1F: return gun_cleanup_frame(&G.scene, G.sysram);   /* SYS 3: the stage's clean-up helper, until it reports done */
    case 0x0F:
        scene_change(&G.scene);
        return 1;
    case 0x10:
        if (G.sub == 0) { G.wait = c[1]; G.sub = 1; }
        if (--G.wait > 0) return 0;
        G.sub = 0;
        return 1;
    case 0x11:
        if (c[1] == 2) load_pack(c[3]);                      /* overlay: DATA_xx scene pack; the script file switch is done by the interpreter */
        return 1;
    case 0x12:
        if (G.pack.nentries) scene_enter(&G.scene, &G.pack, c[1], 0);
        G.scene_entry = c[1];
        walk_scene(G.pack_file, c[1]);
        return 1;
    default:
        G.unknown_cmds++;
        G.unk_mask |= 1u << (c[0] & 31);
        if (W.on && !W.unk_logged[c[0] & 31]) { W.unk_logged[c[0] & 31] = 1; char s[32]; snprintf(s, sizeof s, "UNHANDLED %02x", c[0]); walk_state(s); }
        log_status("unhandled command %02x (%d)", c[0], G.unknown_cmds);
        return 1;
    }
}

static uint16_t peek_cb(void *ud, uint16_t addr)
{
    (void)ud;
    if (addr == 0x7972) return 0;                             /* scripts get the pad wording ("press the A button to draw your blaster"); the stage module keeps the real flag */
    return addr < 0xFFFF ? (uint16_t)((G.sysram[addr] << 8) | G.sysram[addr + 1]) : 0;
}

/* data/save_at: a frame number; at that frame the interpreter state is saved to slot 1 as if a SYS 1 had run (headless save / load test) */
static int save_at_frame = -1;

static void next_statement(void)
{
    spvm_take_snap(&G.vm);                                   /* before the statement runs: variables, file, position (a quick save resumes here) */
    G.pre = G.vm.snap;
    G.pre_filestk = G.vm.filestk;
    G.have_pre = 1;
    spvm_run_statement(&G.vm);
    for (int i = 0; i < G.vm.npokes; i++) { unsigned a = G.vm.pokes[i][0] & 0xFFFE; G.sysram[a] = (uint8_t)(G.vm.pokes[i][1] >> 8); G.sysram[a + 1] = (uint8_t)G.vm.pokes[i][1]; }
    G.statements++;
    memcpy(G.cmd, G.vm.q, (size_t)G.vm.nq * 2);
    G.ncmd = G.vm.nq;
    G.ip = 0;
    G.sub = 0;
    G.phase = PH_CMDS;
}

static void enter_title(void);
static int load_game(int slot);
static void enter_ending(void);

/* SYS 9 n: the sub CPU's main loop goes to state n + 2 ($9808, jump table $166D4): state 3 ($166FA, SYS 9 1) sets $7846 = 1 - the game section is over, the main
 * program goes on to the ending; state 4 ($1670C, SYS 9 2) ends the session and starts over from the title. Returns 1 when the engine left the script. */
static void leave_game(void)
{
    audio_music(0xFF);
    audio_sfx(0x3D);
    audio_voice_stop();
    G.win.active = 0;
    G.gun_on = 0;
    enter_title();
}

static int sys9(int state)
{
    if (state == 3) {
        if (W.on) walk_state("GAME END (SYS 9 1)");
        enter_ending();                                       /* DATA_Y16: the ending sequence, then the title */
        return 1;
    }
    if (state == 4) {
        if (W.on) {                                           /* the walk declined to go on after a save: resume from the newest save, other menu entries get their turn */
            int slot = 0;
            for (int s = SAVE_SLOTS; s >= 1 && !slot; s--) if (save_exists(s)) slot = s;
            if (slot && load_game(slot) == 0) { W.nquit++; walk_state("QUIT -> reload save"); return 1; }
            walk_state("QUIT without a save"); W.done = 1; return 1;
        }
        leave_game();
        return 1;
    }
    return 0;
}

static void game_logic(void)
{
    for (int guard = 0; guard < 64; guard++) {
        switch (G.phase) {
        case PH_RUN:
            next_statement();
            break;
        case PH_CMDS:
            while (G.ip < G.ncmd) {
                int n = spvm_cmd_args(G.cmd[G.ip]);
                if (n < 0) { G.ip = G.ncmd; break; }
                if (!exec_cmd()) return;                     /* still busy: continue next frame */
                G.ip += 1 + n;
            }
            G.phase = PH_END;
            break;
        case PH_END:
            if (G.vm.sub_state >= 0) { int st = G.vm.sub_state; G.vm.sub_state = -1; if (sys9(st)) return; }
            spvm_end_statement(&G.vm);
            if (G.vm.error) { snprintf(G.status, sizeof G.status, "script error at %04x", G.vm.pc); return; }
            if (G.vm.opts.n) { vdp_window_init(&G.vdp); G.menus++; G.phase = PH_MENU; G.menu_sel = W.on ? walk_pick(G.vm.opts.n) : 0; G.menu_n = G.vm.opts.n; return; }
            spvm_settle(&G.vm);
            G.phase = PH_RUN;
            return;                                          /* one statement per frame at most */
        case PH_MENU:
            if (G.pressed & PSP_CTRL_UP) G.menu_sel = (G.menu_sel + G.menu_n - 1) % G.menu_n;
            if (G.pressed & PSP_CTRL_DOWN) G.menu_sel = (G.menu_sel + 1) % G.menu_n;
            if (G.pressed & PSP_CTRL_CROSS) { spvm_select(&G.vm, G.menu_sel); G.phase = PH_RUN; return; }
            if (G.pressed & PSP_CTRL_CIRCLE) { spvm_cancel(&G.vm); G.phase = PH_RUN; return; }
            return;
        }
    }
}

/* ---------------------------------------------------------------- start flow: title, options, opening cinematic */
static int rnd_cb(void *ud, int cnt)
{
    (void)ud;
    static uint32_t x = 0x1234567;
    x = x * 1103515245u + 12345u;
    return 1 + (int)(((x >> 16) & 0x7FFF) % (unsigned)cnt);
}

static int find_file(const char *name)
{
    for (int i = 0; i < G.nnames; i++)
        if (strcasecmp(G.names[i], name) == 0) return i;
    return -1;
}

/* BCD MM SS FF 00 of the CD clock; the clock runs 75 frames a second */
static uint32_t cd_bcd(unsigned frames)
{
    unsigned ff = frames % 75, ss = (frames / 75) % 60, mm = frames / 4500;
    return ((((mm / 10) << 4) | (mm % 10)) << 24) | ((((ss / 10) << 4) | (ss % 10)) << 16) | ((((ff / 10) << 4) | (ff % 10)) << 8);
}

/* the CD clock ($787A): the track-relative time of the playing CD track; without audio data the cinematic counts display frames instead */
static void cd_tick(void)
{
    if (G.cd_on) {
        G.cd_acc += 75;                                       /* 75 clock frames per 60 display frames */
        while (G.cd_acc >= 60) { G.cd_acc -= 60; G.cd_frames++; }
    }
    uint32_t t = audio_cd_time();
    if (t != 0xFFFFFFFFu) G.scene.cd_time = t;
    else G.scene.cd_time = G.cd_on ? cd_bcd(G.cd_frames) : 0xFFFFFFFFu;
}

/* ---- the start-up screens: legal text and the Konami logo, played back from boot.mov (per frame: VRAM block diffs, CRAM, VSRAM, registers) */
static void enter_title(void);

static uint8_t *read_all(const char *path, size_t *len)
{
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    uint8_t *b = (uint8_t *)malloc((size_t)n);
    if (b && fread(b, 1, (size_t)n, f) != (size_t)n) { free(b); b = NULL; }
    fclose(f);
    if (b) *len = (size_t)n;
    return b;
}

static void boot_start(void)
{
    if (!G.mov) G.mov = read_all(GAME_DATA "/boot.mov", &G.mov_len);
    if (!G.mov || G.mov_len < 12 || memcmp(G.mov, "BMV1", 4) != 0) { enter_title(); return; }
    G.mov_frames = (unsigned)(G.mov[4] | (G.mov[5] << 8) | (G.mov[6] << 16) | ((unsigned)G.mov[7] << 24));
    G.mov_pos = 12;
    G.mov_frame = 0;
    vdp_reset(&G.vdp);
    memset(G.vdp.reg, 0, sizeof G.vdp.reg);
    G.phase = PH_BOOT;
}

static void boot_step(void)
{
    if (G.mov_frame >= G.mov_frames || (G.pressed & (PSP_CTRL_START | PSP_CTRL_CROSS))) { enter_title(); return; }
    const uint8_t *p = G.mov + G.mov_pos;
    int flags = p[0];
    unsigned nb = (unsigned)(p[1] | (p[2] << 8));
    p += 3;
    for (unsigned i = 0; i < nb; i++) {
        unsigned b = (unsigned)(p[0] | (p[1] << 8));
        if (b < 1024) memcpy(G.vdp.vram + 64 * b, p + 2, 64);
        p += 66;
    }
    if (flags & 1) { memcpy(G.vdp.cram, p, 128); p += 128; }
    if (flags & 2) { memcpy(G.vdp.vsram, p, 0x50); p += 0x50; }
    if (flags & 4) { memcpy(G.vdp.reg, p, 24); p += 24; }
    G.mov_pos = (size_t)(p - G.mov);
    G.mov_frame++;
    if (G.mov_frame == 985) audio_voice(0x1E);              /* the logo's voice, requested by the original at this frame */
}

/* the title screen: DATA_D2 scene 0 on a fresh VDP */
static void enter_title(void)
{
    vdp_reset(&G.vdp);
    scene_reset(&G.scene, 3);
    G.cd_on = 0;
    if (load_pack(find_file("DATA_D2.BIN")) == 0) {
        scene_change(&G.scene);
        scene_enter(&G.scene, &G.pack, 0, 0);
    }
    G.phase = PH_TITLE;
    G.title_t = 0;
    G.title_sel = 0;
    G.title_saves = save_any();
    audio_cd_play(2);                                         /* the jingle (4.6 s) before the title */
}

static int start_file = 63;                                   /* the script file a new game starts in: SP06; SP01 is the original's own Command Debug menu (chapter select) */

static void start_game(void)
{
    G.cd_on = 0;
    audio_cd_stop();
    audio_music(0xFF);
    audio_sfx(0x3D);
    audio_voice_stop();
    vdp_reset(&G.vdp);
    scene_reset(&G.scene, 3);
    spvm_init(&G.vm, sp_getfile, NULL, start_file);           /* SP06: a new game starts there */
    G.vm.rnd = rnd_cb;
    G.vm.peek = peek_cb;
    G.voice_off = 0;
    memset(G.sysram, 0, sizeof G.sysram);
    G.sysram[0x7973] = (uint8_t)G.opt_aim;
    memset(&G.win, 0, sizeof G.win);
    G.music_id = 0xFF;
    G.cd_track = 0;
    G.scene_entry = 0;
    G.gun_on = 0;
    if (gt_file >= 0) {                                       /* the stage test: jump into the script and load the scene */
        spvm_init(&G.vm, sp_getfile, NULL, gt_file);
        G.vm.rnd = rnd_cb;
        G.vm.peek = peek_cb;
        G.vm.pc = (uint16_t)gt_pc;
        G.pack_file = -1;
        if (load_pack(find_file(gt_pack)) == 0 && G.pack.nentries) { scene_change(&G.scene); scene_enter(&G.scene, &G.pack, gt_entry, 0); }
    }
    G.started = 1;
    G.phase = PH_RUN;
}

/* SYS 1 n: the snapshot the interpreter took, plus the engine's scene / music, into slot n */
static void fill_save(SaveFile *sp, const SpSnap *snap, int slot)
{
    SaveFile s;
    memset(&s, 0, sizeof s);
    s.snap = *snap;
    s.pack_file = G.pack_file;
    s.scene_entry = G.scene_entry;
    s.music = G.music_id;
    s.cd_track = audio_cd_playing() ? G.cd_track : 0;
    s.voice_off = G.voice_off;
    s.slot = slot;
    s.statements = G.statements;
    for (int a = 0; a < 0x8000 && s.nsys < SAVE_SYS_MAX; a++)
        { unsigned w = (unsigned)((G.sysram[2 * a] << 8) | G.sysram[2 * a + 1]); if (w && s.nsys < SAVE_SYS_MAX) { s.sys_addr[s.nsys] = (uint16_t)(a * 2); s.sys_val[s.nsys] = (uint16_t)w; s.nsys++; } }
    *sp = s;
}

static void save_game(int slot)
{
    SaveFile s;
    fill_save(&s, &G.vm.snap, slot);
    int r = save_write(slot, &s);
    log_status(r == 0 ? "save slot %d ok%.0d" : "save slot %d FAILED%.0d", slot, 0);
}

static void toast(const char *msg) { snprintf(G.toast_msg, sizeof G.toast_msg, "%s", msg); G.toast = 120; }

/* QUICK SAVE (L + START, any time the script is running): the state before the statement on screen, so loading it shows that line again */
static void quick_save(void)
{
    if (G.phase >= PH_TITLE || !G.have_pre || G.gun_on || G.vm.error) { toast("CANNOT SAVE HERE"); return; }
    SaveFile s;
    fill_save(&s, &G.pre, 0);
    toast(save_write_x(0, &s, &G.pre_filestk, sizeof G.pre_filestk) == 0 ? "QUICK SAVED" : "SAVE FAILED");
}

/* CONTINUE: resume the game saved in `slot` (the same things start_game does, then the saved state) */
static int load_game(int slot)
{
    SaveFile s;
    SpLst extra;
    memset(&extra, 0, sizeof extra);
    if (save_read_x(slot, &s, &extra, sizeof extra) != 0) return -1;
    G.cd_on = 0;
    audio_cd_stop();
    audio_music(0xFF);
    audio_sfx(0x3D);
    audio_voice_stop();
    vdp_reset(&G.vdp);
    scene_reset(&G.scene, 3);
    spvm_init(&G.vm, sp_getfile, NULL, s.snap.cur_file);
    G.vm.rnd = rnd_cb;
    G.vm.peek = peek_cb;
    spvm_restore(&G.vm, &s.snap);
    if (slot == 0 && extra.cap == G.vm.filestk.cap && extra.n <= sizeof extra.a / sizeof extra.a[0]) G.vm.filestk = extra;      /* the quick save was taken inside a CALL_FILE'd routine */
    G.voice_off = s.voice_off;
    memset(G.sysram, 0, sizeof G.sysram);
    for (int i = 0; i < s.nsys && i < SAVE_SYS_MAX; i++) { unsigned a = s.sys_addr[i] & 0xFFFE; G.sysram[a] = (uint8_t)(s.sys_val[i] >> 8); G.sysram[a + 1] = (uint8_t)s.sys_val[i]; }
    G.sysram[0x7973] = (uint8_t)G.opt_aim;
    memset(&G.win, 0, sizeof G.win);
    G.pack_file = -1;
    if (s.pack_file >= 0 && load_pack(s.pack_file) == 0 && G.pack.nentries) {
        scene_change(&G.scene);
        scene_enter(&G.scene, &G.pack, s.scene_entry, 0);
    }
    G.scene_entry = s.scene_entry;
    G.music_id = s.music;
    G.cd_track = s.cd_track;
    G.checkpoint = s.slot;
    G.statements = s.statements;
    G.gun_on = 0;
    if (s.music != 0xFF && s.music != 0) audio_music(s.music);
    if (s.cd_track) audio_cd_play(s.cd_track);
    G.started = 1;
    G.phase = PH_RUN;
    return 0;
}

/* ---- the opening cinematic: DATA_D1's timeline of (CD time, stub) records at $2929A, each stub a few instructions that start a scene entry / a sound /
 * a palette fade; played against the CD clock (the original follows track 3, 2:12 long). START skips it. */
#define CINE_TABLE 0x2929Au
#define CINE_BASE 0x29298u
#define CINE2_TABLE 0x2A85Cu                 /* DATA_D0: the time of record i at $2A85C + 6 i, its stub offset (from $2A85A) in the word before it */
#define CINE2_BASE 0x2A85Au

static unsigned ov16(const Sgp *p, uint32_t a)
{
    const uint8_t *o = sgp_overlay(p);
    uint32_t i = a - SGP_BASE;
    return i + 2 <= p->data_len ? (unsigned)((o[i] << 8) | o[i + 1]) : 0;
}
static unsigned ov32(const Sgp *p, uint32_t a) { return (ov16(p, a) << 16) | ov16(p, a + 2); }

/* data/cine_log (any file): every scene change / effect / CD command of the opening cinematics goes to data/cine.log with the game frame and the CD clock (test) */
static void cine_log(const char *what, int d0)
{
    static int state;                                        /* 0 unknown, 1 on, -1 off */
    static FILE *f;
    if (state == 0) {
        FILE *t = fopen(GAME_DATA "/cine_log", "rb");
        state = t ? 1 : -1;
        if (t) { fclose(t); f = fopen(GAME_DATA "/cine.log", "w"); }
    }
    if (state == 1 && f) { fprintf(f, "frame %d part %d cd %08x %s %d\n", G.frames, G.cine_part, (unsigned)G.scene.cd_time, what, d0); fflush(f); }
}

static void cine_entry(int n)
{
    cine_log("entry", n);
    scene_change(&G.scene);
    scene_enter(&G.scene, &G.pack, n, 0);
}

/* run one timeline stub: a tiny subset of the 68000 (moveq, bra / bsr to the entry helper, lea, jmp to the kernel slots, word stores) */
static void cine_stub(uint32_t a)
{
    int d0 = 0;
    uint32_t a1 = 0;
    for (int guard = 0; guard < 32; guard++) {
        unsigned op = ov16(&G.pack, a);
        if ((op & 0xFF00) == 0x7000) { d0 = (int)(op & 0xFF); a += 2; continue; }       /* moveq #n, d0 */
        if (op == 0x6000 || op == 0x6100) {                                              /* bra.w / bsr.w */
            int16_t disp = (int16_t)ov16(&G.pack, a + 2);
            uint32_t t = a + 2 + (uint32_t)(int32_t)disp;
            if (t == G.cine_helper) cine_entry(d0);                                      /* scene change + run entry d0 */
            if (op == 0x6000) return;
            a += 4;
            continue;
        }
        if (op == 0x33FC) { a += 8; continue; }                                          /* move.w #imm, abs.l */
        if (op == 0x31FC) {                                                              /* move.w #imm, abs.w: $7846 = -1 / 1 ends the cinematic */
            if (ov16(&G.pack, a + 4) == 0x7846) { G.cine_done = 1; cine_log("end", 0); }
            a += 6;
            continue;
        }
        if (op == 0x4278 || op == 0x5378) { a += 4; continue; }                          /* clr.w / subq.w #1 abs.w (the wait for the CD to start: the clock restarts at once here) */
        if (op == 0x13FC && ov32(&G.pack, a + 4) == 0x0B642D) {                          /* move.b #n, $B642D: the main CPU's plane B name table switch ($FF1570 / $FF157A: VDP register 4 = 6 -> $C000, $FF -> 7 -> $E000) */
            unsigned v = ov16(&G.pack, a + 2) & 0xFF;
            G.vdp.reg[4] = v == 0xFF ? 7 : v ? 6 : G.vdp.reg[4];
            a += 8;
            continue;
        }
        if (op == 0x13FC || op == 0x08F9) { a += 8; continue; }                          /* move.b #imm, abs.l (word RAM flags) / bset #n, abs.l (gate array) */
        if (op == 0x11FC) { a += 6; continue; }                                          /* move.b #imm, abs.w */
        if (op == 0x303C) { d0 = (int)ov16(&G.pack, a + 2); a += 4; continue; }         /* move.w #imm, d0 */
        if (op == 0x43FA) { a1 = a + 2 + (uint32_t)(int32_t)(int16_t)ov16(&G.pack, a + 2); a += 4; continue; }   /* lea pc-rel, a1 */
        if (op == 0x3F00) { a += 2; continue; }                                          /* move.w d0, -(a7) */
        if (op == 0x4EF9) {
            unsigned t = ov32(&G.pack, a + 2);
            if (t == 0xD434 && a1) scene_palette(&G.scene, a1);                          /* palette command */
            else if (t == 0xD46A) scene_change(&G.scene);                                /* scene change only */
            else if (t == 0xD464) scene_enter(&G.scene, &G.pack, d0, 0);
            else if (t == 0xD452) { cine_log("mode", d0); fx_command(d0); }                                        /* $F3F8: camera / scroll mode d0 (the flashes and slides of the opening) */
            else if (t == 0xD476) {                                                      /* CD play: track d0, the clock starts again */
                G.cd_track = d0;
                cine_log("cd", d0);
                audio_cd_play(d0);
                G.cd_frames = G.cd_acc = 0;
                G.scene.cd_time = 0;
            }
            return;
        }
        if (op == 0x4E75) return;
        return;
    }
}

/* part 1: DATA_D1 (CD track 3, 2:12: the disclaimer, the dedication, Moscow 1996, the laboratory, the newspaper ...); part 2: DATA_D0 (track 5, 19 s, then track 4, 4:32:
 * Japan, Neo Kobe City, the SNATCHER title, the robot ...), which the original plays right after it; the game starts when the second timeline ends */
static void enter_cine_part(int part)
{
    int f = find_file(part == 1 ? "DATA_D1.BIN" : "DATA_D0.BIN");
    if (f < 0 || load_pack(f) != 0) { start_game(); return; }
    G.cine_part = part;
    G.cd_on = 1;
    G.cd_frames = G.cd_acc = 0;
    audio_cd_play(part == 1 ? 3 : 5);
    G.cd_track = part == 1 ? 3 : 5;
    G.cine_idx = 0;
    G.cine_done = 0;
    G.cine_helper = part == 1 ? 0x29412u : 0x2AA22u;
    G.cine_table = part == 1 ? CINE_TABLE : CINE2_TABLE;
    G.cine_base = part == 1 ? CINE_BASE : CINE2_BASE;
    G.cine_off = -2;                                         /* both timelines: a record's stub offset is the word before its time */
    G.cine_n = 0;
    while (G.cine_n < 60 && ov16(&G.pack, G.cine_table + 6u * (unsigned)G.cine_n + (uint32_t)G.cine_off) < 0x0400) G.cine_n++;
    G.phase = PH_CINE;
}

static void enter_cine(void) { enter_cine_part(1); }

/* ---- the options window (native): the original draws it with its event engine; here a window in the same style */
#define OPT_ROWS 5
static const char *const OPT_NAMES[OPT_ROWS] = { "DEVICE", "CONTROLS", "SOUND MODE", "AUDIO MIX", "QUIT" };      /* row 3 is "GUN ADJUST" in the original: a light-gun calibration the PSP has no use for */
static const struct { const char *name; int voice, music, duck; } MIXES[3] = { { "BALANCED", 220, 70, 55 }, { "ORIGINAL", 100, 100, 100 }, { "MUSIC LOW", 150, 20, 100 } };
#define SETTINGS_FILE "ms0:/PSP/GAME/SnatcherPSP/settings.txt"

static void apply_mix(void) { audio_set_mix(MIXES[G.opt_mix].voice, MIXES[G.opt_mix].music, MIXES[G.opt_mix].duck); }

/* CONTROLS, SOUND MODE and AUDIO MIX are kept between sessions: "aim sound mix" */
static void settings_save(void)
{
    char b[48];
    snprintf(b, sizeof b, "%d %d %d\n", G.opt_aim, G.opt_sound, G.opt_mix);
    FILE *f = fopen(SETTINGS_FILE, "wb");
    if (f) { fwrite(b, 1, strlen(b), f); fclose(f); }
}

static void settings_load(void)
{
    int a = 1, so = 0, m = 0;
    FILE *f = fopen(SETTINGS_FILE, "rb");
    if (f) { if (fscanf(f, "%d %d %d", &a, &so, &m) < 1) { a = 1; so = 0; m = 0; } fclose(f); }
    G.opt_aim = a != 0;
    G.opt_sound = so != 0;
    G.opt_mix = m >= 0 && m < 3 ? m : 0;
}

static int text_w(const char *s) { int w = 0; for (; *s; s++) w += font_glyph_width((unsigned char)*s); return w; }
static void text_centered(uint32_t *tex, int y, const char *s, uint32_t c);

static void text_at(uint32_t *tex, int x, int y, const char *s, uint32_t c)
{
    for (; *s; s++) x += font_draw_glyph(tex, VDP_STRIDE, x, y, (unsigned char)*s, c);
}

static void text_centered(uint32_t *tex, int y, const char *s, uint32_t c) { text_at(tex, (256 - text_w(s)) / 2, y, s, c); }       /* centred on the 256-pixel picture */

static void options_draw(uint32_t *tex)
{
    const uint32_t PANEL = 0xFF486C00, ROW = 0xFF004800, LIGHT = 0xFF90B46C, YEL = 0xFF00FCFC, GREY = 0xFFB0B0B0, BLUE = 0xFFD89000, WHITE = 0xFFFCFCFC;
    rect_fill(tex, VDP_STRIDE, 32, 24, 192, 176, PANEL);
    rect_fill(tex, VDP_STRIDE, 40, 30, 176, 9, LIGHT);
    text_at(tex, 100, 31, "OPTIONS", WHITE);
    static const int top[OPT_ROWS] = { 44, 72, 116, 145, 172 };
    static const int hgt[OPT_ROWS] = { 22, 38, 22, 21, 23 };
    for (int i = 0; i < OPT_ROWS; i++) {
        int x = i == 4 ? 96 : 41, w = i == 4 ? 62 : 175;
        rect_fill(tex, VDP_STRIDE, x, top[i], w, hgt[i], ROW);
        rect_frame(tex, VDP_STRIDE, x, top[i], w, hgt[i], i == G.opt_sel ? YEL : LIGHT);
        int ty = top[i] + hgt[i] / 2 - 4;
        uint32_t c = i == G.opt_sel ? YEL : GREY;
        if (i == 4) text_at(tex, 114, ty, OPT_NAMES[i], c);
        else text_at(tex, 50, ty, OPT_NAMES[i], c);
    }
    text_at(tex, 128, 51, "PSP PAD", WHITE);
    text_at(tex, 124, 75, "X  SELECT", BLUE);
    text_at(tex, 124, 83, "O  CANCEL", BLUE);
    text_at(tex, 124, 91, "[] BLASTER", BLUE);
    text_at(tex, 124, 99, G.opt_aim ? "AIM  NUB" : "AIM  D-PAD", BLUE);
    text_at(tex, 156, 123, G.opt_sound ? "MONO" : "STEREO", BLUE);
    text_at(tex, 124, 152, MIXES[G.opt_mix].name, BLUE);
}

/* ---- the ending: DATA_Y16's routine ($290D4, called once a frame by the sub CPU's flow state $E22A) is the same kind of timeline as the opening's: 16 records
 * (BCD CD time, stub: entry changes and palette fades) against CD track $13 (7:00), then records with time 0 that run one per frame: wait for the track to end, 5 s
 * pause, fade out, the jingle (track 2), the JUNKER logo (entry 9), wait for START, fade out, done ($7846 = 1). */
#define END_TABLE 0x290FEu
#define END_BASE 0x290FCu
#define END_TIMED 16

static void end_fade(void) { scene_palette(&G.scene, 0x292E2u); }      /* the stub at $292D8: lea $292E2, a1; jmp $D434 */

static void enter_ending(void)
{
    int f = find_file("DATA_Y16.BIN");
    if (f < 0 || load_pack(f) != 0) { leave_game(); return; }
    audio_music(0xFF);
    audio_sfx(0x3D);
    audio_voice_stop();
    G.win.active = 0;
    G.gun_on = 0;
    vdp_reset(&G.vdp);
    scene_reset(&G.scene, 3);
    G.cine_helper = 0x292C8u;
    cine_entry(0);                                           /* the first picture (and the palette the following ones inherit); the timeline's first entry change is entry 1 at 7 s */
    G.cd_on = 1;
    G.cd_frames = G.cd_acc = 0;
    G.end_idx = 0;
    G.end_wait = 0;
    G.end_started = 0;
    G.end_t = 0;
    audio_cd_play(0x13);                                     /* the ending theme (7:00) */
    G.phase = PH_ENDING;
    if (W.on) walk_state("ending");
}

/* the CD track plays (the status $0100 of the BIOS call $D470); tests without audio data count frames instead */
static int end_cd_busy(unsigned frames_if_silent)
{
    if (audio_ready()) return audio_cd_playing();
    return G.end_t < frames_if_silent;
}

static void ending_step(void)
{
    G.end_t++;
    uint32_t now = G.scene.cd_time;
    if (G.end_idx < END_TIMED) {                              /* $290D4: the record is due when its time <= the CD clock */
        uint32_t rec = END_TABLE + 6u * (unsigned)G.end_idx;
        if (ov32(&G.pack, rec) > now) return;
        G.end_idx++;
        cine_stub(END_BASE + ov16(&G.pack, rec - 2));        /* the stub offset of a record is the word BEFORE its time: a fade comes with the time of the picture it follows */
        if (G.end_idx == END_TIMED) G.end_t = 0;
        return;
    }
    switch (G.end_idx) {
    case 16:                                                  /* $2920A: wait for the CD track to end (7 minutes) */
        if (end_cd_busy(421u * 60u)) return;
        G.end_wait = 300;
        G.end_idx = 17;
        break;
    case 17:                                                  /* $2923A: five seconds, then fade out */
        if (--G.end_wait > 0) return;
        G.end_wait = 0x40;
        end_fade();
        G.end_idx = 18;
        break;
    case 18: case 21: case 25:                                /* $29250 / $29280 / $292AE: count $784E down */
        if (G.end_wait == 0) G.end_wait = G.end_idx == 21 ? 0x18 : 0x40;
        if (--G.end_wait > 0) return;
        G.end_idx = G.end_idx == 18 ? 19 : G.end_idx == 21 ? 22 : 26;
        break;
    case 19:                                                  /* $2925C: the jingle */
        audio_cd_play(2);
        G.end_t = 0;
        G.end_idx = 20;
        break;
    case 20:                                                  /* $29266: until it has played */
        if (end_cd_busy(276)) return;
        G.end_wait = 0x18;
        G.end_idx = 21;
        break;
    case 22:                                                  /* $2928C: the JUNKER logo */
        G.end_wait = 300;
        cine_entry(9);
        G.end_idx = 23;
        break;
    case 23:                                                  /* $29280 again: five seconds */
        if (--G.end_wait > 0) return;
        G.end_idx = 24;
        break;
    case 24:                                                  /* $29298: wait for START, then fade out */
        if (!(G.pressed & PSP_CTRL_START)) return;
        G.end_wait = 0x40;
        end_fade();
        G.end_idx = 25;
        break;
    case 26:                                                  /* $292BC: $7846 = 1 - the flow goes on (here: back to the title) */
        leave_game();
        return;
    default:
        G.end_idx = 26;
        break;
    }
}

/* CONTINUE: the four slots (same window style as OPTIONS) */
static int load_slot(int row) { return row < SAVE_SLOTS ? row + 1 : 0; }      /* CONTINUE row -> save slot (0 = the quick save) */

static void load_draw(uint32_t *tex)
{
    const uint32_t PANEL = 0xFF486C00, ROW = 0xFF004800, LIGHT = 0xFF90B46C, YEL = 0xFF00FCFC, GREY = 0xFFB0B0B0, WHITE = 0xFFFCFCFC, RED = 0xFF4040FC;
    rect_fill(tex, VDP_STRIDE, 32, 24, 192, 176, PANEL);
    rect_fill(tex, VDP_STRIDE, 40, 30, 176, 9, LIGHT);
    text_at(tex, 96, 31, "CONTINUE", WHITE);
    for (int i = 0; i <= SAVE_SLOTS; i++) {                   /* rows 0-3: the game's slots, row 4: the quick save */
        int top = 44 + 29 * i;
        SaveFile s;
        int ok = save_read(load_slot(i), &s) == 0;
        rect_fill(tex, VDP_STRIDE, 41, top, 175, 26, ROW);
        rect_frame(tex, VDP_STRIDE, 41, top, 175, 26, i == G.load_sel ? YEL : LIGHT);
        char line[48];
        if (i < SAVE_SLOTS) snprintf(line, sizeof line, "SAVE %d", i + 1);
        else snprintf(line, sizeof line, "QUICK SAVE");
        text_at(tex, 50, top + 3, line, i == G.load_sel ? YEL : GREY);
        if (ok) {
            snprintf(line, sizeof line, "%d STATEMENTS", (int)s.statements);
            text_at(tex, 50, top + 14, line, WHITE);
        } else {
            text_at(tex, 50, top + 14, "EMPTY", GREY);
        }
    }
    if (G.load_msg > 0) text_at(tex, 76, 189, "NOTHING SAVED THERE", RED);
    else text_at(tex, 52, 189, "X  LOAD    O  BACK", WHITE);
}

static void flow_logic(void)
{
    unsigned go = PSP_CTRL_START | PSP_CTRL_CROSS;
    switch (G.phase) {
    case PH_BOOT:
        boot_step();
        break;
    case PH_TITLE:
        if (++G.title_t == 140) {
            if (G.title_saves) { scene_obj_ctl(&G.scene, 0, 17); G.title_sel = 1; }      /* object 17 toggles between "NEW GAME" and "CONTINUE" selected; saves exist: start on CONTINUE */
            else scene_obj_ctl(&G.scene, 0, 16);                                       /* "NEW GAME" with its arrow appears (object 16: started by the overlay's code in the original) */
        }
        if (G.title_t > 140 && (G.buttons & PSP_CTRL_LTRIGGER) && (G.pressed & PSP_CTRL_TRIANGLE)) {      /* chapter select: the original's debug menu, SP01 */
            start_file = 58;
            start_game();
            start_file = 63;
            break;
        }
        if (G.title_saves && G.title_t > 140 && (G.pressed & (PSP_CTRL_UP | PSP_CTRL_DOWN))) { scene_obj_ctl(&G.scene, 0, 17); G.title_sel ^= 1; audio_sfx(0x38); }
        if (G.pressed & go) {
            if (G.title_t < 140) break;                                                // the choice is not on screen yet
            if (G.title_saves && G.title_sel == 1) { G.phase = PH_LOAD; G.load_sel = 0; G.load_msg = 0; while (G.load_sel < SAVE_SLOTS && !save_exists(load_slot(G.load_sel))) G.load_sel++; audio_sfx(0x38); }
            else { G.phase = PH_OPTIONS; G.opt_sel = 4; audio_sfx(0x38); }              /* the original plays effect $38 here */
        }
        break;
    case PH_ENDING:
        ending_step();
        break;
    case PH_LOAD:
        if (G.load_msg > 0) G.load_msg--;
        if (G.pressed & PSP_CTRL_UP) G.load_sel = (G.load_sel + SAVE_SLOTS) % (SAVE_SLOTS + 1);
        if (G.pressed & PSP_CTRL_DOWN) G.load_sel = (G.load_sel + 1) % (SAVE_SLOTS + 1);
        if (G.pressed & PSP_CTRL_CIRCLE) G.phase = PH_TITLE;
        if (G.pressed & (PSP_CTRL_CROSS | PSP_CTRL_START)) {
            if (save_exists(load_slot(G.load_sel))) { if (load_game(load_slot(G.load_sel)) != 0) G.load_msg = 120; }
            else G.load_msg = 120;
        }
        break;
    case PH_OPTIONS:
        if (G.pressed & PSP_CTRL_UP) G.opt_sel = (G.opt_sel + OPT_ROWS - 1) % OPT_ROWS;
        if (G.pressed & PSP_CTRL_DOWN) G.opt_sel = (G.opt_sel + 1) % OPT_ROWS;
        if (G.opt_sel == 2 && (G.pressed & (PSP_CTRL_LEFT | PSP_CTRL_RIGHT | PSP_CTRL_CROSS))) { G.opt_sound ^= 1; audio_set_mono(G.opt_sound); settings_save(); }
        if (G.opt_sel == 3 && (G.pressed & (PSP_CTRL_LEFT | PSP_CTRL_RIGHT | PSP_CTRL_CROSS))) {      /* the next preset, and a voice clip to judge it by */
            G.opt_mix = (G.opt_mix + ((G.pressed & PSP_CTRL_LEFT) ? 2 : 1)) % 3;
            apply_mix();
            audio_voice(48);
            settings_save();
        }
        if (G.opt_sel == 1 && (G.pressed & (PSP_CTRL_LEFT | PSP_CTRL_RIGHT | PSP_CTRL_CROSS))) { G.opt_aim ^= 1; audio_sfx(0x38); settings_save(); }
        if (G.pressed & PSP_CTRL_CIRCLE) G.phase = PH_TITLE;
        if ((G.pressed & PSP_CTRL_START) || (G.opt_sel == 4 && (G.pressed & PSP_CTRL_CROSS))) { audio_pcm(0x38); enter_cine(); }    /* PCM sound $38, then track 3 */
        break;
    case PH_CINE: {
        if (G.pressed & PSP_CTRL_START) { start_game(); break; }
        uint32_t now = G.scene.cd_time;
        while (G.cine_idx < G.cine_n) {
            uint32_t rec = G.cine_table + 6u * (unsigned)G.cine_idx;
            if (ov32(&G.pack, rec) > now) break;
            G.cine_idx++;
            cine_stub(G.cine_base + ov16(&G.pack, (uint32_t)((int32_t)rec + G.cine_off)));
            now = G.scene.cd_time;                           /* a stub may have started another CD track: the clock begins again */
        }
        if (G.cine_done || (G.cine_idx >= G.cine_n && G.cd_frames > 75u * (G.cine_part == 1 ? 140u : 300u))) {
            if (G.cine_part == 1) enter_cine_part(2);
            else start_game();
        }
        break;
    }
    default: break;
    }
}

/* ---------------------------------------------------------------- public */
/* animation commands $9D / $9F / $AD (sounds started by an object's script) */
static void anim_sound(int kind, int id)
{
    if (kind == 0) { G.music_id = id; audio_music(id); }
    else if (kind == 1) audio_sfx(id);
    else if (!G.voice_off) audio_pcm(id);
}

int game_init(void)
{
    scene_set_sound_hook(anim_sound);
    {
        FILE *f = fopen(GAME_DATA "/gun_test", "rb");
        if (f) { if (fscanf(f, "%d %i %23s %d", &gt_file, &gt_pc, gt_pack, &gt_entry) == 4) gt_auto = 1; fclose(f); }
    }
    {
        FILE *f = fopen(GAME_DATA "/save_at", "rb");
        if (f) { char b[16] = {0}; if (fread(b, 1, 15, f) > 0) save_at_frame = atoi(b); fclose(f); }
    }
    memset(&G, 0, sizeof G);
    memset(&W, 0, sizeof W);
    {
        FILE *f = fopen(GAME_DATA "/walk", "rb");
        if (f) {
            char b[96] = {0};
            if (fread(b, 1, sizeof b - 1, f) > 0) {
                int v[18], n = 0;
                char *q = b;
                while (n < 18) { char *e; long x = strtol(q, &e, 10); if (e == q) break; v[n++] = (int)x; q = e; }
                if (n > 0) W.max_frames = v[0];
                if (n > 1) W.start_file = v[1];
                for (int i = 2; i < n && W.nforced < 16; i++) W.forced[W.nforced++] = v[i];
            }
            W.on = 1;
            fclose(f);
            remove(GAME_DATA "/out/walk.log");
        }
    }
    settings_load();                                         /* CONTROLS (aim with the nub unless D-pad), SOUND MODE and AUDIO MIX of the last session */
    G.pack_file = -1;
    {                                                         /* data/no_audio: silent run with the frame-count CD clock (deterministic tests) */
        FILE *f = fopen(GAME_DATA "/no_audio", "rb");
        if (f) fclose(f); else audio_init();
    }
    audio_set_mono(G.opt_sound);
    apply_mix();
    load_names();
    load_speakers();
    if (font_load(GAME_DATA "/font.bin") != 0) return -1;
    snprintf(G.status, sizeof G.status, "start");
    sgp_load(&G.items, GAME_DATA "/gfx/ITEMS.sgp");
    if (G.items.nentries) gun_set_subcode(sgp_overlay(&G.items), G.items.data_len);
    audio_test_load();
    {
        FILE *f = fopen(GAME_DATA "/item_test", "rb");
        if (f) { if (fscanf(f, "%d %d", &item_test[0], &item_test[1]) != 2) item_test[0] = -1; fclose(f); }
    }
    {                                                         /* data/ending_test: start the ending sequence at once (tests) */
        FILE *f = fopen(GAME_DATA "/ending_test", "rb");
        if (f) { fclose(f); start_game(); enter_ending(); return 0; }
    }
    {                                                         /* data/start_game: skip the title and the cinematic (tests) */
        FILE *f = fopen(GAME_DATA "/start_game", "rb");
        if (f) { fclose(f); if (W.on && W.start_file > 0) start_file = W.start_file; start_game(); start_file = 63; return G.vm.error ? -2 : 0; }
    }
    boot_start();
    return 0;
}

void game_set_analog(int x, int y) { G.an_x = x; G.an_y = y; }
void game_set_ff(int on) { G.ff = on; }

void game_frame(unsigned buttons)
{
    if (W.on) { buttons = walk_buttons(); walk_tick(); }
    G.buttons = buttons;
    audio_test_run(G.frames);
    if (save_at_frame >= 0 && G.frames == save_at_frame && G.started) { spvm_take_snap(&G.vm); save_game(1); }
    if (item_test[0] >= 0 && G.frames == 100) scene_item(&G.scene, &G.items, item_test[0], item_test[1]);
    G.pressed = buttons & ~G.prev;
    if (G.phase < PH_TITLE && (buttons & PSP_CTRL_LTRIGGER)) {      /* L + START: quick save, L + SELECT: quick load (the START press must not also turn a page) */
        if (G.pressed & PSP_CTRL_START) { quick_save(); G.pressed &= ~(unsigned)PSP_CTRL_START; }
        if (G.pressed & PSP_CTRL_SELECT) toast(load_game(0) == 0 ? "QUICK LOADED" : "NO QUICK SAVE");
    }
    if (G.toast > 0) G.toast--;
    if (G.phase >= PH_TITLE) flow_logic();
    else game_logic();
    cd_tick();
    if (G.phase != PH_BOOT) scene_step(&G.scene, &G.vdp);
    G.prev = buttons;
    G.frames++;
}

void game_render(void)
{
    if (G.phase != PH_BOOT) scene_apply(&G.scene, &G.vdp);
    vdp_window_split(&G.vdp, G.phase < PH_TITLE && (G.win.active || G.phase == PH_MENU) ? G.scene.win_style : -1);     /* the window's H-int: rows 50-57 of the planes from scanline 144 / 160 / 168 on */
    vdp_render(&G.vdp, texbuf, VDP_A | VDP_B | VDP_S);        /* writes every pixel of the picture: no clear needed */
    if (G.phase == PH_OPTIONS) options_draw(texbuf);
    if (G.phase == PH_LOAD) load_draw(texbuf);
    if (G.phase == PH_TITLE && G.title_t > 140) text_centered(texbuf, 214, "L + TRIANGLE  CHAPTER SELECT", 0xFFFCFCFC);
    if (G.gun_on && G.opt_aim && (G.sysram[0x78F9] & 1)) {         /* the crosshair (the blaster is drawn) */
        int cx = G.aim_x, cy = G.aim_y + 8;
        rect_fill(texbuf, VDP_STRIDE, cx - 6, cy, 5, 1, 0xFF3030FF);
        rect_fill(texbuf, VDP_STRIDE, cx + 2, cy, 5, 1, 0xFF3030FF);
        rect_fill(texbuf, VDP_STRIDE, cx, cy - 6, 1, 5, 0xFF3030FF);
        rect_fill(texbuf, VDP_STRIDE, cx, cy + 2, 1, 5, 0xFF3030FF);
    }
    if (G.phase < PH_TITLE) {
        win_draw(texbuf);
        if (G.phase == PH_MENU) menu_draw(texbuf);
    }
    if (G.toast > 0) {                                              /* QUICK SAVED / QUICK LOADED ... */
        int w = text_w(G.toast_msg);
        rect_fill(texbuf, VDP_STRIDE, (256 - w) / 2 - 5, 6, w + 10, 13, 0xFF202020);
        rect_frame(texbuf, VDP_STRIDE, (256 - w) / 2 - 5, 6, w + 10, 13, 0xFF90B46C);
        text_at(texbuf, (256 - w) / 2, 10, G.toast_msg, 0xFFFCFCFC);
    }
}

const char *game_status(void) { return G.status; }

void game_report(char *out, int n)
{
    char at[160];
    audio_selftest(at, sizeof at);
    snprintf(out, (size_t)n, "frames %d statements %d menus %d file %d pc %04x unhandled_mask %08x error %d pack %d gun_skipped %d checkpoint %d gun_state %d shots %d hits %d\n%s ready %d cd_playing %d cd_time %08x phase %d end_idx %d scene_cd %08x\n",
             G.frames, G.statements, G.menus, G.vm.cur_file, G.vm.pc, (unsigned)G.unk_mask, G.vm.error, G.pack_file, G.gun_skipped, G.checkpoint,
             (G.sysram[0x78E8] << 8) | G.sysram[0x78E9], (G.sysram[0x7908] << 8) | G.sysram[0x7909], (G.sysram[0x790C] << 8) | G.sysram[0x790D], at,
             audio_ready(), audio_cd_playing(), (unsigned)audio_cd_time(), G.phase, G.end_idx, (unsigned)G.scene.cd_time);
    int nz_tiles = 0, nz_names = 0, nz_cram = 0;                      /* a quick look at the video memory: is anything there to draw? */
    for (int i = 0; i < 0xC000; i++) nz_tiles += G.vdp.vram[i] != 0;
    for (int i = 0xC000; i < 0xF000; i++) nz_names += G.vdp.vram[i] != 0;
    for (int i = 0; i < 128; i++) nz_cram += G.vdp.cram[i] != 0;
    size_t l = strlen(out);
    snprintf(out + l, (size_t)n - l, "vdp: tile bytes %d name table bytes %d cram bytes %d reg1 %02x reg16 %02x vs %d %d uploading %d pack %d entry %d\n", nz_tiles, nz_names, nz_cram,
             G.vdp.reg[1], G.vdp.reg[16], G.scene.vs[0], G.scene.vs[1], scene_busy(&G.scene), G.pack_file, G.scene_entry);
}
int game_frames(void) { return G.frames; }
int game_walk_done(void)
{
    static int logged;
    if (W.on && W.done && !logged) { logged = 1; walk_state("END"); }
    return W.on && W.done;
}
