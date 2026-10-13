"""Names and semantics of the 75 script opcodes ($00-$4A) of the SP*.BIN script interpreter (SUBCODE $16974 and handlers $16E08-$17776).

How the interpreter works (all verified against the disassembly, see NOTES.md "Script VM"):
  * a script is a tree of nodes; a2 = script base ($1A800), a3 = node pointer, a6 = operand stack, a5 = queue of scene commands ($9940);
  * every node = opcode byte + operands whose kinds come from the table at $16CDC (see tools/sp.py): none / nested node / 16-bit value;
  * an *expression* node leaves its result in d5; a *command* node appends (command id, arguments) to the queue at $9940, and the
    second dispatcher at $FFC4 (table $FFE2, ids $00-$21) executes those commands over the following frames (message, wait, scene change ...);
  * variables are bit fields in a table at $9C60: a 16-bit descriptor = byte offset (bits 15-7), bit position (bits 6-4), width-1 (bits 3-0);
    descriptor $000F is the 16-bit register 0 (the player's menu selection), $0100 is a 1-bit flag, ...;
  * `jsr $16C90` at the top of a command handler is the replay guard: commands only fire when the interpreter is not replaying a saved
    choice journal (the game saves a progress by remembering the chosen branches, not the program counter).

Confidence: H = handler read and usage consistent, M = handler read, name inferred from usage, L = role identified, exact meaning open.
"""

# op: (NAME, kind, confidence, description)
#   kind: expr (returns d5), cmd (queues a scene command), flow (control flow), data (argument container)
OPS = {
    0x00: ("OBJ", "cmd", "H", "OBJ (ARGS slot op): queue cmd $09 = object control. op 0 start/unfreeze, 1 freeze, 2 start + show, 4 mark, 5 delete; slot = object slot ($7A00 + slot*$50) of the animation VM"),
    0x01: ("ADD", "expr", "H", "ADD a b: sum (operands are variables, values or nested expressions, see the signature)"),
    0x02: ("ADD", "expr", "H", "ADD a b: sum"),
    0x03: ("ADD", "expr", "H", "ADD a b: sum"),
    0x04: ("MSG", "cmd", "M", "MSG id: queue cmd $0D = show message id (plays the voice clip through $150F4; ids that have an entry in table $13FEC also run that scene-table entry). In most files id indexes the FF-terminated string list (see sptext.py)"),
    0x05: ("PCM", "cmd", "M", "PCM id: queue cmd $0C = play PCM sound id ($150EE, one at a time)"),
    0x06: ("AND", "expr", "H", "AND a b: bitwise and (conditions are 0 / -1)"),
    0x07: ("AND", "expr", "H", "AND a b"),
    0x08: ("AND", "expr", "H", "AND a b"),
    0x09: ("AND", "expr", "H", "AND a b"),
    0x0A: ("MUSIC", "cmd", "M", "MUSIC id: queue cmd $07 = start music id ($150FA, d1=1, tracked in $980E); $FF stops"),
    0x0B: ("CALL_FILE", "flow", "H", "CALL_FILE (ARGS file offset): call into another script file, pushes (file, return offset) on the stack at $98B2; RET_FILE ($3A) returns"),
    0x0C: ("CALL", "flow", "H", "CALL offset: run the statement at `offset` as a subroutine (return address kept on the stack at $98E0); it ends with RET ($2D)"),
    0x0D: ("CDDA", "cmd", "H", "CDDA track: queue cmd $0E = play CD audio track (BIOS MSCPLAY1) and wait until the drive reports playing"),
    0x0E: ("INC", "flow", "H", "INC var: add 1 to the bit-field variable unless it already holds its maximum"),
    0x0F: ("SFX", "cmd", "M", "SFX id: queue cmd $1C = start sound id on the second channel ($150FA, d1=0, tracked in $980F; $3D stops)"),
    0x10: ("EQ", "expr", "H", "EQ a b: 1 when equal, else 0"),
    0x11: ("EQ", "expr", "H", "EQ a b: 1 when equal, else 0"),
    0x12: ("EQ", "expr", "H", "EQ a b: 1 when equal, else 0"),
    0x13: ("CLR", "flow", "H", "CLR var: set the variable to 0"),
    0x14: ("SET1", "flow", "H", "SET1 var: set every bit of the variable (flag on)"),
    0x15: ("HIST", "expr", "L", "HIST n: look n up in the list at $98D8 (positions the script has jumped from), -1 when absent; usually compared with a script offset: `EQ (HIST 1) off` = we came from `off`"),
    0x16: ("GT", "expr", "H", "GT a b: 1 when a > b (unsigned)"),
    0x17: ("GE", "expr", "H", "GE a b: 1 when a >= b (unsigned)"),
    0x18: ("IF_ELSE_GOTO", "flow", "H", "IF_ELSE_GOTO target cond then: when cond is true run `then`, otherwise continue with the node at `target` (if / else-if chains)"),
    0x19: ("IF_ELSE_GOTO", "flow", "H", "IF_ELSE_GOTO target var then: same with a variable as the condition"),
    0x1A: ("IF", "flow", "H", "IF (cond) (then): run `then` when cond is non-zero"),
    0x1B: ("IF", "flow", "H", "IF var (then): run `then` when the variable is non-zero"),
    0x1C: ("SET", "flow", "H", "SET var imm: assign"),
    0x1D: ("SET", "flow", "H", "SET var (expr): assign the value of a nested expression"),
    0x1E: ("ARGS", "data", "M", "argument tuple (two values); runs as a SEQ when executed on its own"),
    0x1F: ("ARGS", "data", "M", "argument tuple (value, node)"),
    0x20: ("ARGS", "data", "H", "ARGS a b: pair of 16-bit values, the argument of SAY ($43) and OBJ ($00)"),
    0x21: ("ARGS", "data", "H", "ARGS a b: pair, the argument of CALL_FILE / GOTO_FILE (file, offset)"),
    0x22: ("ARGS", "data", "M", "ARGS tuple (raw, value)"),
    0x23: ("ARGS", "data", "H", "ARGS a b: pair, the argument of SYS ($42) and OBJ ($00)"),
    0x24: ("TAGGED", "data", "M", "TAGGED tag (node): argument with a raw tag word and a nested node"),
    0x25: ("SEQ", "flow", "H", "SEQ (a) (b): run a, then b (statement sequence; the usual list is a right-nested chain of SEQ)"),
    0x26: ("SEQ_JUMP", "flow", "H", "SEQ_JUMP target (a): run a; the sequence continues at `target` (statements need not be contiguous)"),
    0x27: ("SEQ1", "flow", "M", "SEQ1 (a): sequence element with a single nested statement"),
    0x28: ("LT", "expr", "H", "LT a b: 1 when a < b (unsigned)"),
    0x29: ("LT", "expr", "H", "LT var imm"),
    0x2A: ("LE", "expr", "H", "LE a b: 1 when a <= b (unsigned)"),
    0x2B: ("GOTO", "flow", "H", "GOTO offset: continue at `offset` in the current file (stored as the pending jump $9802)"),
    0x2C: ("GOTO_FILE", "flow", "H", "GOTO_FILE (ARGS file offset): load script file `file` (SP index = file - 57) and continue at `offset`; file may be an expression"),
    0x2D: ("RET", "flow", "H", "RET: end of a CALLed routine / end of a block (does nothing)"),
    0x2E: ("NOT", "expr", "H", "NOT (expr): 1 when zero"),
    0x2F: ("NOT", "expr", "H", "NOT var: 1 when the variable is zero"),
    0x30: ("BLOCK", "flow", "H", "BLOCK (stmt): run the nested statement (top-level statements start with it)"),
    0x31: ("OR", "expr", "H", "OR a b: bitwise or"),
    0x32: ("OR", "expr", "H", "OR a b"),
    0x33: ("OR", "expr", "H", "OR a b"),
    0x34: ("LABEL", "flow", "M", "LABEL n (body): a numbered entry (menu item / topic); runs its body"),
    0x35: ("LABEL", "flow", "M", "LABEL n: numbered entry without a body"),
    0x36: ("TOPIC", "flow", "L", "TOPIC (body): pushes the current journal depth ($9840) and runs the body (choice nesting)"),
    0x37: ("TOPIC", "flow", "L", "TOPIC without a body"),
    0x38: ("CHOICE", "flow", "M", "CHOICE n (body): branch of the player's choice journal: runs `body` when the journal entry at the current depth is n; live mode records n instead"),
    0x39: ("TOPIC_END", "flow", "L", "TOPIC_END: pops the journal depth pushed by TOPIC"),
    0x3A: ("RET_FILE", "flow", "H", "RET_FILE: return from CALL_FILE (reloads the caller's file when it differs)"),
    0x3B: ("CALLER", "expr", "L", "CALLER offset: search the CALL stack ($98E0) for `offset`"),
    0x3C: ("CALLER", "expr", "L", "CALLER n: value from the CALL stack ($98E0)"),
    0x3D: ("SCENE", "cmd", "H", "SCENE hhll: hh = overlay file index (DATA_xx, see the file table), ll = scene-table entry. Queues $0F (scene change), $11 (load overlay at $28000 when different), $12 (run scene entry ll through $F68E)"),
    0x3E: ("RANDOM_OF", "flow", "M", "RANDOM_OF var (items): run one randomly chosen item and store its number in var"),
    0x3F: ("NEXT_OF", "flow", "H", "NEXT_OF var (items): run item number `var`, then advance var (saturating at the last item): successive visits give successive lines"),
    0x40: ("SWITCH", "flow", "L", "SWITCH var (selector, cases...): value dispatch (1 use)"),
    0x41: ("SYS", "cmd", "M", "SYS n: system call without argument (n = 0 - 12, see NOTES)"),
    0x42: ("SYS", "cmd", "M", "SYS (ARGS n param): system call: 0 flag $78C3, 1 queue $1E, 2 queue $21, 3 queue $1F, 4 queue $18, 5 PEEK param, 6 POKE param, 7 queue $1D, 8 queue $15 / $09, 9 $9808, 10 $79FE, 11 sound driver, 12 clear progress flags"),
    0x43: ("SAY", "cmd", "H", "SAY (ARGS speaker offset): queue cmd $08 = the dialogue window: speaker/window id and the byte offset of the line in the text area ($1E000 + offset, FF-terminated)"),
    0x44: ("SAY", "cmd", "H", "SAY offset: dialogue line without a speaker value"),
    0x45: ("OBJ_WAIT", "cmd", "H", "OBJ_WAIT slot: queue cmd $09 sub 3 = wait until the object finished its animation"),
    0x46: ("WAIT_KEY", "cmd", "H", "WAIT_KEY: queue cmd $0A = wait for a button press (at most 60 s)"),
    0x47: ("WAIT_MUSIC", "cmd", "M", "WAIT_MUSIC: queue cmd $13 = wait until the music finished ($980E clear, at most 45 s)"),
    0x48: ("WAIT_CD", "cmd", "H", "WAIT_CD: queue cmd $0B = wait until the CD audio stopped"),
    0x49: ("WAIT_SFX", "cmd", "M", "WAIT_SFX: queue cmd $19 = wait until the second sound channel finished ($980F clear)"),
    0x4A: ("WAIT", "cmd", "H", "WAIT n: queue cmd $10 = wait n frames"),
}

assert sorted(OPS) == list(range(0x4B))

SPEAKERS = {}      # filled by hand as speakers are identified (SAY's first argument): 4 = receptionist in SP06, 3 = Gillian ...


def name(op):
    return OPS[op][0]
