#include <string.h>
#include "spvm.h"
#include "spvm_table.h"

static const uint16_t LMASK[17] = { 0, 1, 3, 7, 15, 31, 63, 127, 255, 511, 1023, 2047, 4095, 8191, 16383, 32767, 65535 };
#define STEP_LIMIT 200000u

/* ---------------------------------------------------------------- lists ($10700 ...) */
static void lst_init(SpLst *l, int cap) { l->cap = (uint8_t)cap; l->n = 0; }
static int lst_append(SpLst *l, uint16_t v) { if (l->n >= l->cap) return 0; l->a[l->n++] = v; return 1; }
static void lst_roll(SpLst *l, uint16_t v)
{
    if (l->n >= l->cap) { memmove(l->a, l->a + 1, (size_t)(l->n - 1) * 2); l->n--; }
    l->a[l->n++] = v;
}
static void lst_pop(SpLst *l) { if (l->n) l->n--; }
static int lst_get(const SpLst *l, int i, uint16_t *v) { if (i < 0 || i >= l->n) return 0; *v = l->a[i]; return 1; }
static int lst_last(const SpLst *l, uint16_t *v) { return lst_get(l, l->n - 1, v); }
static int lst_pop_last(SpLst *l, uint16_t *v) { if (!l->n) return 0; *v = l->a[--l->n]; return 1; }
static int lst_find(const SpLst *l, uint16_t v) { for (int i = 0; i < l->n; i++) if (l->a[i] == v) return 1; return 0; }

/* ---------------------------------------------------------------- raw access */
static unsigned bt(const SpVm *v, uint32_t a) { return a < v->dlen ? v->d[a] : 0; }
static unsigned wd(const SpVm *v, uint32_t a) { return (bt(v, a) << 8) | bt(v, a + 1); }

static void types(const SpVm *v, uint32_t a, int *k, int *t2, int *t3)    /* $16A3E */
{
    unsigned op = bt(v, a);
    if (op > 0x4A) op = 0;
    *k = SP_OPS[op].k; *t2 = SP_OPS[op].t2; *t3 = SP_OPS[op].t3;
}
static int hand(const SpVm *v, uint32_t a)
{
    unsigned op = bt(v, a);
    return op <= 0x4A ? SP_OPS[op].h : -1;
}
static int jflag(const SpVm *v, uint32_t a)                               /* $16A64 */
{
    int k, t2, t3;
    types(v, a, &k, &t2, &t3);
    return ((t2 | t3) & 8) != 0;
}
static uint32_t skip(const SpVm *v, uint32_t a)                           /* $1699A */
{
    for (int guard = 0; jflag(v, a) && guard < 4096; guard++) a = wd(v, a + 1);
    int t[3];
    types(v, a, &t[0], &t[1], &t[2]);
    a++;
    for (int i = 0; i < 3; i++) {
        if (t[i] == 0 || t[i] == 7) continue;
        if (t[i] == 4) a = skip(v, a);
        else a += 2;
    }
    return a;
}
static uint32_t skiphdr(const SpVm *v, uint32_t a) { return jflag(v, a) ? a + 3 : a + 1; }     /* $16A30 */
static int is_seq(const SpVm *v, uint32_t a) { return hand(v, a) == H_SEQ; }                   /* $16A6E */
static int label_first(const SpVm *v, uint32_t a, unsigned *n)                                  /* $16A8E */
{
    int k, t2, t3;
    types(v, a, &k, &t2, &t3);
    if (k != 4) return 0;
    a = skiphdr(v, a);
    if (hand(v, a) == H_LABEL) { *n = wd(v, a + 1); return 1; }
    return 0;
}
static unsigned count(const SpVm *v, uint32_t a)                          /* $16BE2 */
{
    unsigned n = 1;
    for (int guard = 0; guard < 4096; guard++) {
        if (!is_seq(v, a)) return n & 0xFF;
        unsigned d7;
        if (label_first(v, a, &d7)) n = (n + ((d7 - 1) & 0xFF)) & 0xFF;
        int k, t2, t3;
        types(v, a, &k, &t2, &t3);
        if (t2 == 7) return n & 0xFF;
        if (jflag(v, a)) a = wd(v, a + 1);
        else a = skip(v, a + 1);
        n = (n + 1) & 0xFF;
    }
    return n & 0xFF;
}
static uint32_t element(const SpVm *v, uint32_t a, unsigned idx)          /* $16C32 */
{
    unsigned r = idx & 0xFF;
    for (int guard = 0; guard < 4096; guard++) {
        if (!is_seq(v, a)) return a;
        unsigned d7;
        if (label_first(v, a, &d7)) r = (r - ((d7 - 1) & 0xFF)) & 0xFF;
        r = (r - 1) & 0xFF;
        int sr = r > 127 ? (int)r - 256 : (int)r;
        if (sr <= 0) return skiphdr(v, a);
        if (jflag(v, a)) { a = wd(v, a + 1); continue; }
        int k, t2, t3;
        types(v, a, &k, &t2, &t3);
        if (k == 4) a = skip(v, a + 1);
        else a += 3;
    }
    return a;
}

/* ---------------------------------------------------------------- variables ($16B14 / $16B80) */
uint16_t spvm_getvar(const SpVm *v, uint16_t desc)
{
    unsigned byte = (desc >> 7) & 0x1FF;
    uint32_t x = ((uint32_t)v->mem[byte] << 24) | ((uint32_t)v->mem[byte + 1] << 16) | ((uint32_t)v->mem[byte + 2] << 8);
    unsigned n = ((desc >> 4) & 7) + (desc & 15) + 1;
    x = (x << n) | (x >> (32 - n));
    return (uint16_t)(x & LMASK[(desc & 15) + 1]);
}
void spvm_setvar(SpVm *v, uint16_t desc, uint16_t val)
{
    unsigned w = (desc & 15) + 1;
    uint32_t m = LMASK[w], x = val & m;
    unsigned n = ((desc >> 4) & 7) + w;
    uint32_t mm = ~m;
    mm = (mm >> n) | (mm << (32 - n));
    x = (x >> n) | (x << (32 - n));
    unsigned byte = (desc >> 7) & 0x1FF;
    uint32_t cur = ((uint32_t)v->mem[byte] << 24) | ((uint32_t)v->mem[byte + 1] << 16) | ((uint32_t)v->mem[byte + 2] << 8);
    cur = (cur & mm) | x;
    v->mem[byte] = (uint8_t)(cur >> 24);
    v->mem[byte + 1] = (uint8_t)(cur >> 16);
    v->mem[byte + 2] = (uint8_t)(cur >> 8);
}

/* ---------------------------------------------------------------- the guard ($16C90) */
static int guard(const SpVm *v)
{
    if (v->opts.n) return 0;
    if (v->pending != 0xFFFF) return 0;
    if (v->f9805 == 0) return v->depth == v->journal.n;
    uint16_t t;
    if (!lst_last(&v->topic, &t)) return 1;
    return !((t & 0xFF) >= v->depth);
}

static void emit(SpVm *v, int n, const uint16_t *w)
{
    for (int i = 0; i < n && v->nq < SP_QMAX; i++) v->q[v->nq++] = w[i];
}
#define EMIT(...) do { uint16_t w_[] = { __VA_ARGS__ }; emit(v, (int)(sizeof w_ / 2), w_); } while (0)

/* ---------------------------------------------------------------- evaluation */
static uint16_t exec_node(SpVm *v, uint32_t a3);

static uint16_t eval(SpVm *v, int t, uint32_t a3, uint32_t *end)           /* $16ACA */
{
    if (t == 3 || t == 5) { *end = a3 + 2; return (uint16_t)wd(v, a3); }
    if (t == 1) { *end = a3 + 2; return spvm_getvar(v, (uint16_t)wd(v, a3)); }
    uint16_t d5 = exec_node(v, a3);
    *end = skip(v, a3);
    return d5;
}

static uint16_t bin_op(SpVm *v, uint32_t a3, int op)
{
    int k, t2, t3;
    types(v, a3, &k, &t2, &t3);
    uint32_t a4, e;
    uint16_t x = eval(v, k, a3 + 1, &a4);
    uint16_t y = eval(v, t2, a4, &e);
    switch (op) {
    case H_ADD: return (uint16_t)(x + y);
    case H_AND: return x & y;
    case H_OR: return x | y;
    case H_EQ: return x == y ? 0xFFFF : 0;
    case H_LE: return x <= y ? 0xFFFF : 0;
    case H_LT: return x < y ? 0xFFFF : 0;
    case H_GE: return x >= y ? 0xFFFF : 0;
    default: return x > y ? 0xFFFF : 0;                                    /* H_GT */
    }
}

static void load_file(SpVm *v, int idx)
{
    uint32_t len = 0;
    const uint8_t *p = v->getfile ? v->getfile(v->ud, idx, &len) : 0;
    if (p) { v->d = p; v->dlen = len; }
    else v->error = 1;
}

static uint16_t exec_node(SpVm *v, uint32_t a3)                            /* $16974 */
{
    int h = hand(v, a3);
    if (h < 0 || ++v->steps > STEP_LIMIT) { v->error = 1; return 0; }
    int k, t2, t3;
    switch (h) {
    case H_BLOCK:
        return exec_node(v, a3 + 1);
    case H_SEQ: {
        unsigned cnt = count(v, a3);
        for (unsigned i = 1; i <= cnt; i++) exec_node(v, element(v, a3, i));
        return 0;
    }
    case H_IF: {
        uint32_t a4;
        types(v, a3, &k, &t2, &t3);
        uint16_t d5 = eval(v, k, a3 + 1, &a4);
        return d5 ? exec_node(v, a4) : 0;
    }
    case H_IFELSE: {
        uint32_t a4;
        types(v, a3, &k, &t2, &t3);
        unsigned tgt = wd(v, a3 + 1);
        uint16_t d5 = eval(v, k, a3 + 3, &a4);
        return exec_node(v, d5 ? a4 : tgt);
    }
    case H_SWITCH: {
        unsigned sel = spvm_getvar(v, (uint16_t)wd(v, a3 + 1)) & 0xFF;
        uint32_t a4 = a3 + 3;
        for (int guard_n = 0; guard_n < 1024; guard_n++) {
            if (is_seq(v, a4)) {
                unsigned d7;
                if (!label_first(v, a4, &d7)) return 0;
                a4 = skiphdr(v, a4);
                if ((d7 & 0xFF) == sel) break;
                a4 = skip(v, a4);
            } else {
                unsigned d7 = wd(v, a4 + 1);
                if ((d7 & 0xFF) != sel) return 0;
                break;
            }
        }
        return exec_node(v, a4 + 3);
    }
    case H_NEXTOF: {
        unsigned cnt = count(v, a3 + 3);
        uint16_t desc = (uint16_t)wd(v, a3 + 1);
        unsigned cur = spvm_getvar(v, desc) & 0xFF;
        exec_node(v, element(v, a3 + 3, (cur + 1) & 0xFF));
        if (!v->opts.n) {
            unsigned nx = (cur + 1) & 0xFF;
            if (nx != cnt) spvm_setvar(v, desc, (uint16_t)nx);
        }
        return 0;
    }
    case H_RANDOMOF: {
        uint16_t desc = (uint16_t)wd(v, a3 + 1);
        unsigned cnt = count(v, a3 + 3);
        int r = (v->rnd && cnt) ? v->rnd(v->ud, (int)cnt) : 1;
        exec_node(v, element(v, a3 + 3, (unsigned)r));
        spvm_setvar(v, desc, (uint16_t)r);
        return 0;
    }
    case H_CHOICE: {
        if (v->pending != 0xFFFF) return 0;
        uint16_t n = (uint16_t)wd(v, a3 + 1);
        if (v->depth == v->journal.n) { lst_append(&v->opts, n); return 0; }
        uint16_t j;
        if (!lst_get(&v->journal, v->depth, &j) || j != n) return 0;
        v->depth++;
        exec_node(v, a3 + 3);
        if (v->depth == v->journal.n && !v->opts.n) v->f9805 = 0xFF;
        v->depth--;
        return 0;
    }
    case H_LABEL:
        types(v, a3, &k, &t2, &t3);
        return t2 == 7 ? 0 : exec_node(v, a3 + 3);
    case H_RET:
        return 0;
    case H_TOPIC: {
        if (!guard(v)) return 0;
        uint16_t d7 = 0;
        lst_last(&v->topic, &d7);
        if ((d7 & 0xFF) >= v->depth) return 0;
        lst_append(&v->topic, v->depth);
        types(v, a3, &k, &t2, &t3);
        return t2 == 4 ? exec_node(v, a3 + 1) : 0;
    }
    case H_TOPIC_END:
        if (guard(v)) lst_pop(&v->topic);
        return 0;
    case H_SET1:
        if (guard(v)) spvm_setvar(v, (uint16_t)wd(v, a3 + 1), 0xFFFF);
        return 0;
    case H_CLR:
        if (guard(v)) spvm_setvar(v, (uint16_t)wd(v, a3 + 1), 0);
        return 0;
    case H_INC: {
        if (!guard(v)) return 0;
        uint16_t desc = (uint16_t)wd(v, a3 + 1);
        uint16_t mx = LMASK[(desc & 15) + 1], cur = spvm_getvar(v, desc);
        if (cur != mx) spvm_setvar(v, desc, (uint16_t)(cur + 1));
        return 0;
    }
    case H_SET: {
        if (!guard(v)) return 0;
        uint32_t e;
        types(v, a3, &k, &t2, &t3);
        uint16_t desc = (uint16_t)wd(v, a3 + 1);
        uint16_t d5 = eval(v, t2, a3 + 3, &e);
        spvm_setvar(v, desc, d5);
        return 0;
    }
    case H_GOTO: {
        if (!guard(v)) return 0;
        types(v, a3, &k, &t2, &t3);
        uint32_t a4 = a3 + 1;
        if (k != 5) {
            unsigned f = wd(v, a4 + 1);
            a4 += 3;
            if (f != v->cur_file) {
                EMIT(0x11, 1, 0xA800, f);
                v->cur_file = (uint16_t)f;
                v->next_file = (int)f;
            }
        }
        v->pending = (uint16_t)wd(v, a4);
        return 0;
    }
    case H_CALLFILE: {
        if (!guard(v)) return 0;
        lst_append(&v->filestk, v->cur_file);
        types(v, a3, &k, &t2, &t3);
        uint32_t a4 = a3 + 1;
        if (k != 5) {
            unsigned f = wd(v, a4 + 1);
            EMIT(0x11, 1, 0xA800, f);
            v->cur_file = (uint16_t)f;
            v->next_file = (int)f;
            a4 += 3;
        }
        uint16_t d7;
        if (!lst_get(&v->calls, 0, &d7)) d7 = v->pc;
        lst_append(&v->filestk, d7);
        v->pending = (uint16_t)wd(v, a4);
        return 0;
    }
    case H_RETFILE: {
        uint16_t d7;
        if (lst_pop_last(&v->filestk, &d7)) v->pending = d7;
        if (lst_pop_last(&v->filestk, &d7) && d7 != v->cur_file) {
            EMIT(0x11, 1, 0xA800, d7);
            v->cur_file = d7;
            v->next_file = d7;
        }
        return 0;
    }
    case H_CALL: {
        lst_append(&v->calls, v->pc);
        v->pc = (uint16_t)wd(v, a3 + 1);
        exec_node(v, v->pc);
        uint16_t d7;
        if (lst_pop_last(&v->calls, &d7)) v->pc = d7;
        return 0;
    }
    case H_HIST: {
        uint16_t d7;
        int n = (int)(wd(v, a3 + 1) & 0xFF);
        return lst_get(&v->hist, v->hist.n - n, &d7) ? d7 : 0xFFFF;
    }
    case H_CALLER: {
        types(v, a3, &k, &t2, &t3);
        if (k == 5) return lst_find(&v->calls, (uint16_t)wd(v, a3 + 1)) ? 1 : 0;
        unsigned x = wd(v, a3 + 1);
        if ((x & 0xFF) == 0) return v->pc;
        uint16_t d7;
        return lst_get(&v->calls, v->calls.n - (int)(x & 0xFF), &d7) ? d7 : 0xFFFF;
    }
    case H_SAY: {
        if (!guard(v)) return 0;
        types(v, a3, &k, &t2, &t3);
        uint32_t a4 = a3 + 1;
        uint16_t sp = 0;
        if (k == 4) { sp = (uint16_t)wd(v, a4 + 1); a4 += 3; }
        EMIT(0x08, sp, wd(v, a4));
        return 0;
    }
    case H_SCENE: {
        if (!guard(v)) return 0;
        unsigned d7 = wd(v, a3 + 1);
        if (d7 == v->cur_scene) return 0;
        if ((d7 >> 8) == (unsigned)(v->cur_scene >> 8)) EMIT(0x0F);
        else EMIT(0x0F, 0x11, 2, 0x8000, d7 >> 8);
        EMIT(0x12, d7 & 0xFF);
        v->cur_scene = (uint16_t)d7;
        return 0;
    }
    case H_OBJ:
        if (guard(v)) EMIT(0x09, wd(v, a3 + 4), wd(v, a3 + 2));
        return 0;
    case H_OBJWAIT:
        if (guard(v)) EMIT(0x09, 3, wd(v, a3 + 1));
        return 0;
    case H_SFX: if (guard(v)) EMIT(0x1C, wd(v, a3 + 1)); return 0;
    case H_WAITSFX: if (guard(v)) EMIT(0x19); return 0;
    case H_MSG: if (guard(v)) EMIT(0x0D, wd(v, a3 + 1)); return 0;
    case H_PCM: if (guard(v)) EMIT(0x0C, wd(v, a3 + 1)); return 0;
    case H_WAITKEY: if (guard(v)) EMIT(0x0A); return 0;
    case H_MUSIC: if (guard(v)) EMIT(0x07, wd(v, a3 + 1)); return 0;
    case H_WAITMUSIC: if (guard(v)) EMIT(0x13); return 0;
    case H_CDDA: if (guard(v)) EMIT(0x0E, wd(v, a3 + 1)); return 0;
    case H_WAITCD: if (guard(v)) EMIT(0x0B); return 0;
    case H_WAIT: if (guard(v)) EMIT(0x10, wd(v, a3 + 1)); return 0;
    case H_SYS: {
        if (!guard(v)) return 0;
        types(v, a3, &k, &t2, &t3);
        uint32_t a4 = a3 + 1;
        if (k == 4) a4++;
        unsigned n = wd(v, a4);
        switch (n) {
        case 0: EMIT(0x04); break;
        case 1:
            EMIT(0x1E, wd(v, a3 + 4));
            v->saved = 1;
            spvm_take_snap(v);
            break;
        case 2: EMIT(0x21); break;
        case 3: EMIT(0x1F); break;
        case 4: EMIT(0x18); v->sys4 = (int)wd(v, a3 + 4); break;
        case 5: return v->peek ? v->peek(v->ud, (uint16_t)wd(v, a3 + 4)) : 0;
        case 6:
            if (v->npokes < 16) { v->pokes[v->npokes][0] = (uint16_t)wd(v, a3 + 5); v->pokes[v->npokes][1] = (uint16_t)wd(v, a3 + 7); v->npokes++; }
            break;
        case 7: EMIT(0x1D, wd(v, a3 + 4) == 0 ? 0 : 1); break;
        case 8:
            if (wd(v, a3 + 4) != 0) EMIT(0x15, wd(v, a3 + 8), wd(v, a3 + 10));
            else EMIT(0x09, 2, 1);
            break;
        case 9: v->sub_state = (int)((wd(v, a3 + 4) + 2) & 0xFFFF); break;
        case 10: break;
        case 11: v->sound_call = (int)wd(v, a3 + 4); break;
        case 12:
            v->mem[0x9C95 - 0x9C60] &= 0xF8;
            memset(v->mem + (0x9C96 - 0x9C60), 0, 0x12A);
            v->cleared = 1;
            break;
        case 13: EMIT(0x1B, wd(v, a3 + 5), wd(v, a3 + 8), wd(v, a3 + 10)); break;
        default: v->error = 1; break;
        }
        return 0;
    }
    case H_ADD: case H_AND: case H_OR: case H_EQ: case H_LE: case H_LT: case H_GE: case H_GT:
        return bin_op(v, a3, h);
    case H_NOT: {
        uint32_t e;
        types(v, a3, &k, &t2, &t3);
        return eval(v, k, a3 + 1, &e) == 0 ? 0xFFFF : 0;
    }
    default:
        v->error = 1;
        return 0;
    }
}

/* ---------------------------------------------------------------- outer loop */
void spvm_init(SpVm *v, SpFileFn getfile, void *ud, int start_file)
{
    memset(v, 0, sizeof *v);
    v->getfile = getfile;
    v->ud = ud;
    lst_init(&v->opts, 31); lst_init(&v->journal, 15); lst_init(&v->topic, 8);
    lst_init(&v->filestk, 18); lst_init(&v->hist, 3); lst_init(&v->calls, 16);
    v->cur_scene = 0xFFFF;
    v->pending = 0xFFFF;
    v->next_file = -1;
    v->sub_state = -1;
    v->sound_call = -1;
    v->cur_file = (uint16_t)start_file;
    v->seed = 1;
    load_file(v, start_file);
}

void spvm_take_snap(SpVm *v)
{
    memcpy(v->snap.mem, v->mem, sizeof v->snap.mem);
    { uint16_t r; v->snap.pc = lst_get(&v->calls, 0, &r) ? r : v->pc; }      /* $14F4E: the outermost call site, else the statement */
    v->snap.cur_file = v->cur_file;
    v->snap.cur_scene = v->cur_scene;
    v->snap.hist = v->hist;
}

void spvm_restore(SpVm *v, const SpSnap *s)
{
    memcpy(v->mem, s->mem, sizeof v->mem);
    v->cur_file = s->cur_file;
    v->cur_scene = s->cur_scene;
    v->hist = s->hist;
    load_file(v, s->cur_file);
    v->pc = s->pc;
    v->pending = 0xFFFF;
    v->depth = 0;
    v->f9805 = 0;
    v->next_file = -1;
    v->nq = 0;
    lst_init(&v->opts, 31); lst_init(&v->journal, 15); lst_init(&v->topic, 8);
    lst_init(&v->filestk, 18); lst_init(&v->calls, 16);
}

void spvm_run_statement(SpVm *v)
{
    v->f9805 = 0;
    v->nq = 0;
    v->next_file = -1;
    v->steps = 0;
    v->npokes = 0;
    v->saved = v->cleared = 0;
    v->sub_state = v->sound_call = -1;
    exec_node(v, v->pc);
}

void spvm_end_statement(SpVm *v)
{
    if (v->next_file >= 0) { load_file(v, v->next_file); v->next_file = -1; }
    if (v->pending != 0xFFFF) {
        lst_roll(&v->hist, v->pc);
        v->pc = v->pending;
        v->pending = 0xFFFF;
    }
}

void spvm_select(SpVm *v, int index)
{
    if (index >= 0 && index < v->opts.n) lst_append(&v->journal, v->opts.a[index]);
    v->opts.n = 0;
}

void spvm_cancel(SpVm *v)
{
    uint16_t d7 = 0;
    lst_last(&v->topic, &d7);
    if (d7 != v->journal.n) lst_pop(&v->journal);
    v->opts.n = 0;
}

void spvm_settle(SpVm *v)
{
    uint16_t d0 = 0;
    lst_last(&v->topic, &d0);
    if (v->journal.n > d0) v->journal.n = (uint8_t)d0;
    v->opts.n = 0;
}

int spvm_cmd_args(int c)
{
    switch (c) {
    case 0x04: case 0x0A: case 0x0B: case 0x0F: case 0x13: case 0x18: case 0x19: case 0x1F: case 0x21: return 0;
    case 0x07: case 0x0C: case 0x0D: case 0x0E: case 0x10: case 0x12: case 0x1C: case 0x1D: case 0x1E: return 1;
    case 0x08: case 0x09: case 0x15: return 2;
    case 0x11: case 0x1B: return 3;
    default: return -1;
    }
}
