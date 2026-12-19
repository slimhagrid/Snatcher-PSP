SNATCHER PSP
============

A native PSP port of Snatcher (Sega CD, USA, Konami 1994): the game engine is rewritten for the PSP, it is not an emulator. The game data is converted
from the user's own disc; nothing of the game is included in the source.

INSTALL
  Copy the folder SnatcherPSP (EBOOT.PBP and data/) to ms0:/PSP/GAME/ on the Memory Stick. About 220 MB.
  Built for the PSP's full memory (MEMSIZE) and tested on a PSP and in PPSSPP; the older PSP-1000 has not been tried.
  Saves, settings and a timing log are written next to it: ms0:/PSP/GAME/SnatcherPSP/saves/, settings.txt, perf.txt.

CONTROLS
  D-pad UP / DOWN   choose in menus
  CROSS             confirm, turn the page, hold = type fast
  CIRCLE            confirm in dialogue, back / cancel in menus
  START             skip the opening cinematic, confirm
  R (hold)          fast-forward (dialogue, fades, cutscenes; cuts a voice clip)
  SELECT            picture size (4:3 / pixel aspect / 1:1 / stretch)  - press and release it alone
  L                 smooth / sharp picture                           - press and release it alone
  L + START         QUICK SAVE: saves right here, any time the story is running (not in a shooting stage)
  L + SELECT        QUICK LOAD
  Shooting stages:  analog nub moves the crosshair (OPTIONS > CONTROLS: D-pad instead), SQUARE draws / holsters the blaster, CROSS fires.

OPTIONS (title screen > NEW GAME, before the opening)
  CONTROLS   aim with the nub or the D-pad
  SOUND MODE stereo / mono
  AUDIO MIX  BALANCED (voices 220 %, music / effects / CD 70 % and lowered further while a voice speaks), ORIGINAL (all as recorded), MUSIC LOW (voices 150 %, music 20 %)
  Your choices are remembered.

SAVING
  The game saves where the original does: the SAVE entries of the Metal Gear menu (4 slots). CONTINUE on the title screen loads one.
  The quick save is a fifth, separate slot (QUICK SAVE in the CONTINUE list). Loading it shows the line you were on again; it does not restore
  animation positions. Files: ms0:/PSP/GAME/SnatcherPSP/saves/slot1-4.sav and quick.sav.

TITLE SCREEN EXTRAS
  L + TRIANGLE  CHAPTER SELECT: the original game's own debug menu (acts, sections, shooting stages, music) - jump to any part of the game.

TEST FILES (only for development)
  data/debug (any file) shows the frame counter and engine status in the corner.

KNOWN LIMITS
  Voiced lines play without text, as in the original (the game data has no transcripts of the clips).
  Sound is a recreation of the original's FM / PCM chips and CD tracks, judged by ear only. The ending plays through to the credits (tried on a PSP-3000); its fades between pictures are cuts, not the original's fades (see NOTES.md).
