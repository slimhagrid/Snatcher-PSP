# Technical overview

This document describes how the port is built. It contains no game data; addresses mentioned are locations in the original Sega CD
programs, given so that the tools can be followed with a disassembler of your own copy.

## Pipeline

```
Snatcher (USA).cue / .bin
   |  tools/extract_disc.py            ISO9660 files + system area + CD audio (WAV)            -> extracted/
   |  tools/gen_optable.py             script opcode table of the sub-CPU program              -> src/spvm_table.h
   |  tools/m68k2c.py                  shooting-stage module (sub CPU) translated to C         -> src/gun_gen.c
   |  tools/m68k2c_main.py             scroll / raster-effect code (main CPU) translated to C  -> src/fx_gen.c
   |  tools/gamedata.py (+fontpack)    scripts, file table, font, speaker names                -> extracted/psp/
   |  tools/scene_graph.py, palflow.py which scene follows which -> palettes / plane size       -> extracted/psp/gfx_init.json, gfx_reg16.json
   |  tools/gfxpack.py                 scene packs (.sgp)                                      -> extracted/psp/gfx/
   |  tools/voiceconv.py               voice clips and PCM sounds                              -> extracted/psp/snd/
   |  tools/audioconv.py               CD audio -> IMA-ADPCM streams (.sad)                    -> extracted/psp/audio/
   |  tools/audiocap.py, audiobuild.py FM / PSG / PCM chip write logs of the original drivers  -> extracted/psp/snd/*.snd
   |  tools/bootmovie.py               the start-up screens as a VDP movie                     -> extracted/psp/boot.mov
   v
tools/build.sh  (psp-cmake)            EBOOT.PBP + data/                                       -> dist/SnatcherPSP/
```

## The engine (`src/`)

| File | |
|---|---|
| `main.c` | PSP start-up, display list, input, perf log, the data viewer / self-test modes |
| `game.c` | game flow: boot screens, title, options, the two-part opening, the script loop, command menu, dialogue window, saves, chapter select, ending |
| `spvm.c`, `spvm.h`, `spvm_table.h` | the script interpreter (expression-tree scripts), a statement-exact port of the original interpreter; the opcode table is generated |
| `anim.c` | scene entries, the object / animation VM, palette queue and fades, camera, event engine, sprite builder |
| `sgp.c`, `snlz.c` | scene pack reader and the game's LZ decompressor |
| `vdp.c` | a Mega Drive style VDP in software: planes A / B, sprites, priorities, per-line scroll, raster stretches; output is a texture the GE draws |
| `fx.c`, `fx_gen.c` | the original main-CPU scroll / raster effect code, translated to C, run on a RAM image with a small VDP port model |
| `gun.c`, `gun_gen.c` | the shooting stages: the original stage module translated to C, objects shared with `anim.c` |
| `audio.c`, `snd.c`, `ym2612.c`, `psg.c`, `rf5c.c` | PSP audio thread, chip emulation driven by the captured write logs, ADPCM CD streams, voice clips |
| `text.c`, `gfx.c` | text drawing and GE helpers |
| `save.c` | saves on the Memory Stick |

## Verification with the original code

`tools/scdsim.py` runs both 68000 programs of the disc (main CPU and sub CPU) under `unicorn` with the Sega CD hardware stubbed. It is a
*reverse-engineering oracle*, not an emulator for playing. The port is compared with it:

* `tools/spvm2.py` / `spvm2_check.py`: the script interpreter, statement by statement, against the original interpreter.
* `tools/animvm.py`, `scenerender.py`, `sgp_check.py`: scene entries rendered by a Python reference and compared with the on-device renderer in PPSSPP.
* `tools/hintview.py`: plays the horizontal interrupts of a frame (text window, scroll effects) for comparisons.
* `tools/palq_check.py`: the palette queue.
* `tools/audiocap.py`: runs the original sound drivers and records every write to the sound chips; the PSP replays those logs.
* The scroll-effect engine and the shooting-stage module are the original code translated to C and were compared with the original frame by frame.

## Conventions and pitfalls

* All converters write below `extracted/`; the build copies `extracted/psp/` into the game folder as `data/`.
* The engine reads the original script and scene bytes unchanged wherever possible (the data is big-endian, the PSP little-endian: use the helpers).
* Test runs in PPSSPP (`tools/game_check.py`, `sgp_check.py`) stage into the same memory stick folder you play from and need PPSSPP's software
  renderer for exact frame dumps. They put your settings back, but do not kill them half way while a game of yours is open.
