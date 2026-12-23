"""Lightweight zero-dependency XInput gamepad reader for handheld navigation."""

from __future__ import annotations

import ctypes
import sys
import time
from ctypes import wintypes
from typing import Optional, Set

# XInput button bitmasks
DPAD_UP = 0x0001
DPAD_DOWN = 0x0002
DPAD_LEFT = 0x0004
DPAD_RIGHT = 0x0008
BTN_START = 0x0010
BTN_BACK = 0x0020
BTN_LB = 0x0100
BTN_RB = 0x0200
BTN_A = 0x1000
BTN_B = 0x2000
BTN_X = 0x4000
BTN_Y = 0x8000

_BUTTON_NAMES = {
    DPAD_UP: "DPAD_UP",
    DPAD_DOWN: "DPAD_DOWN",
    DPAD_LEFT: "DPAD_LEFT",
    DPAD_RIGHT: "DPAD_RIGHT",
    BTN_LB: "LB",
    BTN_RB: "RB",
    BTN_A: "A",
    BTN_B: "B",
    BTN_X: "X",
    BTN_Y: "Y",
    BTN_START: "START",
}


class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", wintypes.WORD),
        ("bLeftTrigger", wintypes.BYTE),
        ("bRightTrigger", wintypes.BYTE),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class _XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", wintypes.DWORD),
        ("Gamepad", _XINPUT_GAMEPAD),
    ]


def _load_xinput():
    if not sys.platform.startswith("win"):
        return None
    for dll in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            lib = ctypes.WinDLL(dll)
            lib.XInputGetState.argtypes = [wintypes.DWORD, ctypes.POINTER(_XINPUT_STATE)]
            lib.XInputGetState.restype = wintypes.DWORD
            return lib
        except OSError:
            continue
    return None


STICK = 16000                   # half way: a resting stick drifts
REPEAT_AFTER, REPEAT_EVERY = 0.4, 0.1
_DIRECTIONS = DPAD_UP | DPAD_DOWN | DPAD_LEFT | DPAD_RIGHT


class GamepadPoller:
    """XInput poller for controller 0..3: presses, with held directions repeating.

    The left stick counts as the D-pad.
    """

    def __init__(self, dll=None, clock=time.monotonic) -> None:
        self._dll = dll if dll is not None else _load_xinput()
        self._clock = clock
        self._repeat_at = 0.0
        self._prev_buttons: int = 0
        self.connected: bool = False

    def poll_pressed(self) -> Set[str]:
        """Return newly pressed button names since the previous poll."""
        if self._dll is None:
            self.connected = False
            return set()
        state = _XINPUT_STATE()
        buttons = 0
        found = False
        for idx in range(4):
            try:
                if self._dll.XInputGetState(idx, ctypes.byref(state)) == 0:
                    pad = state.Gamepad
                    buttons = int(pad.wButtons)
                    for value, low, high in ((pad.sThumbLX, DPAD_LEFT, DPAD_RIGHT),
                                             (pad.sThumbLY, DPAD_DOWN, DPAD_UP)):
                        if abs(value) > STICK:
                            buttons |= high if value > 0 else low
                    found = True
                    break
            except Exception:
                continue
        self.connected = found
        if not found:
            self._prev_buttons = 0
            return set()
        newly_pressed = buttons & ~self._prev_buttons
        self._prev_buttons = buttons
        now = self._clock()
        if newly_pressed & _DIRECTIONS:
            self._repeat_at = now + REPEAT_AFTER
        elif buttons & _DIRECTIONS and now >= self._repeat_at:
            newly_pressed |= buttons & _DIRECTIONS
            self._repeat_at = now + REPEAT_EVERY
        return {name for mask, name in _BUTTON_NAMES.items() if newly_pressed & mask}
