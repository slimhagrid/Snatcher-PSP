"""PPSSPP's graphics setting the headless tests need.

The test dumps (tools/game_check.py, tools/sgp_check.py) read the PSP's frame buffer back from video memory, which PPSSPP only keeps exact with
`SoftwareRenderer = True` (with the hardware renderer the dump is a wrong picture - grey, wrong colours). That mode is slow (the game runs at about 20 fps), so
it must not stay on while someone plays: `software_renderer()` switches it on for the duration of a test and puts the user's value back, even after an error;
if a test was killed in between, the next call (or `restore()`) restores the saved settings first.

    with ppsspp_cfg.software_renderer():
        ... run PPSSPP ...
"""
import contextlib
import os
import re
import shutil

STICK = os.environ.get("PPSSPP_MEMSTICK") or os.path.join(os.path.expanduser("~"), "Documents", "PPSSPP")
INI = os.path.join(STICK, "PSP", "SYSTEM", "ppsspp.ini")
SAVED = INI + ".bak_user_settings"


def restore():
    """put the user's settings back if a test run was interrupted"""
    if os.path.exists(SAVED):
        shutil.copyfile(SAVED, INI)
        os.remove(SAVED)


def _set(value):
    text = open(INI, encoding="utf-8").read()
    text = re.sub(r"(?m)^SoftwareRenderer = .*$", "SoftwareRenderer = %s" % value, text)
    open(INI, "w", encoding="utf-8", newline="").write(text)


@contextlib.contextmanager
def software_renderer():
    if not os.path.exists(INI):
        yield
        return
    restore()
    shutil.copyfile(INI, SAVED)
    try:
        _set("True")
        yield
    finally:
        restore()
