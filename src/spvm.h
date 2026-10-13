#ifndef SPVM_H
#define SPVM_H
#include <stdint.h>

/* Script interpreter of the original game (SUBCODE $16974 and handlers): C port of tools/spvm2.py, which is verified against the original code in
 * the oracle (tools/spvm2_check.py). A script is a tree of nodes in a byte stream; running one top-level statement queues scene commands. */
#define SP_QMAX 512

typedef struct { uint8_t cap, n; uint16_t a[32]; } SpLst;      /* the byte-count / word-array lists of $10700 */

typedef struct SpVm SpVm;
typedef const uint8_t *(*SpFileFn)(void *ud, int file_index, uint32_t *len);     /* file index 57 + n = SPnn.BIN */

/* what SYS 1 saves ($14F12): the variables, where the script resumes (the outermost CALL site, else the statement), the history and the scene */
typedef struct {
    uint8_t mem[0x400];
    uint16_t pc, cur_file, cur_scene;
    SpLst hist;
} SpSnap;

struct SpVm {
    const uint8_t *d;                       /* current script file */
    uint32_t dlen;
    SpFileFn getfile;
    void *ud;
    uint16_t (*peek)(void *ud, uint16_t addr);        /* SYS 5: read a word of the sub CPU's memory */
    int (*rnd)(void *ud, int count);                   /* RANDOM_OF: a number in 1 ... count */
    uint8_t mem[0x400];                     /* the variable table ($9C60...) */
    uint16_t pc, pending, cur_scene, cur_file;         /* $9800, $9802, $980A, $980C */
    uint8_t depth, f9805;                   /* $9804, $9805 */
    SpLst opts, journal, topic, filestk, hist, calls;  /* $9852, $9892, $9840, $98B2, $98D8, $98E0 */
    uint16_t q[SP_QMAX];                    /* the command words of the statement being run ($9940) */
    int nq;
    int next_file;                          /* a file switch queued by the statement (applied when it ends), -1 = none */
    /* side effects of SYS calls for the engine */
    int sub_state;                          /* SYS 9: new state of the main loop ($9808), -1 = none */
    int sound_call;                         /* SYS 11 argument, -1 = none */
    uint16_t pokes[16][2];                  /* SYS 6: (address, value) */
    int npokes;
    int sys4;                               /* SYS 4: the shooting stage requested */
    int saved;                              /* SYS 1 requested a checkpoint */
    SpSnap snap;                            /* the state SYS 1 captured */
    int cleared;                            /* SYS 12 cleared the progress variables */
    uint32_t steps;                         /* nodes executed in the current statement (runaway guard) */
    int error;
    uint32_t seed;                          /* default RNG state */
};

void spvm_init(SpVm *v, SpFileFn getfile, void *ud, int start_file);
/* $16870: run the statement at pc; the queued command words are v->q[0 .. nq) */
void spvm_run_statement(SpVm *v);
/* $16892 after the commands have run: apply a pending jump; the options on offer are v->opts (empty: the statement is complete) */
void spvm_end_statement(SpVm *v);
/* continue a saved game: variables, script file / position, history; choice state cleared */
void spvm_take_snap(SpVm *v);                      /* what SYS 1 does (also used by the save test hook) */
void spvm_restore(SpVm *v, const SpSnap *s);
void spvm_select(SpVm *v, int index);   /* the player picked options[index] */
void spvm_cancel(SpVm *v);              /* the player pressed cancel */
void spvm_settle(SpVm *v);              /* no options left: the journal falls back to the last topic */
uint16_t spvm_getvar(const SpVm *v, uint16_t desc);
void spvm_setvar(SpVm *v, uint16_t desc, uint16_t val);

/* the command words of the queue ($9940): number of argument words per command id (-1 = unknown) */
int spvm_cmd_args(int cmd);

#endif
