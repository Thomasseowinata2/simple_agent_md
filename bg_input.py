"""Input for a window that is not in the foreground.

How this works, and why it is not simply "post a click":

Limbus Company is a Unity game, and Unity does not take its mouse position
from the messages Windows sends it -- it polls the OS cursor with
GetCursorPos. It also ignores mouse input entirely while it believes it is
unfocused. Measured on the real game:

    posted WM_MOUSEMOVE, window unfocused ............ no reaction
    real cursor moved over a button, unfocused ....... no reaction
    real cursor + spoofed focus messages ............. identical to focused

So the recipe is: convince the game it is focused by posting the activation
messages it listens for, then put the real cursor on the target and post the
button event. The foreground window never changes, so your keyboard focus
stays in whatever you are actually using.

The cost is that the real cursor has to visit the click point for a moment.
`restore_cursor` puts it straight back, so in practice the pointer twitches
for about a tenth of a second per click.
"""
import ctypes
import ctypes.wintypes as wt
import random
import time

import winapi
from winapi import client_origin_on_screen, user32

WM_ACTIVATE = 0x0006
WM_SETFOCUS = 0x0007
WM_NCACTIVATE = 0x0086
WM_ACTIVATEAPP = 0x001C
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_CHAR = 0x0102
WM_SETCURSOR = 0x0020
MK_LBUTTON = 0x0001
MK_RBUTTON = 0x0002
HTCLIENT = 1
WA_ACTIVE = 1
MAPVK_VK_TO_VSC = 0

VK_CODES = {
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "tab": 0x09, "backspace": 0x08, "shift": 0x10,
    "ctrl": 0x11, "alt": 0x12,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
}
EXTENDED_KEYS = {0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22}


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def cursor_position():
    point = POINT()
    user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


def _vk_for(key):
    key = key.lower()
    if key in VK_CODES:
        return VK_CODES[key]
    if len(key) == 1:
        code = user32.VkKeyScanW(ctypes.c_wchar(key))
        if code == -1:
            raise ValueError(f"key not typeable on this layout: {key!r}")
        return code & 0xFF
    raise ValueError(f"unknown key: {key!r}")


def _lparam(x, y):
    return (int(y) & 0xFFFF) << 16 | (int(x) & 0xFFFF)


class BackgroundInput:
    """Drives a window that stays behind whatever you are working in."""

    name = "background"

    def __init__(self, hwnd, delay_range=(0.1, 0.2), restore_cursor=True,
                 settle=0.06):
        self.hwnd = hwnd
        self.delay_range = delay_range
        self.restore_cursor = restore_cursor
        # How long to let the game's input poll notice the cursor before and
        # after the button event. Below ~40ms clicks start getting dropped.
        self.settle = settle

    # -- plumbing -----------------------------------------------------------
    def _post(self, msg, wparam, lparam):
        user32.PostMessageW(wt.HWND(self.hwnd), ctypes.c_uint(msg),
                            wt.WPARAM(wparam), wt.LPARAM(lparam))

    def _pause(self):
        time.sleep(random.uniform(*self.delay_range))

    def claim_focus(self):
        """Tell the window it is active without actually activating it."""
        self._post(WM_ACTIVATEAPP, 1, 0)
        self._post(WM_NCACTIVATE, 1, 0)
        self._post(WM_ACTIVATE, WA_ACTIVE, 0)
        self._post(WM_SETFOCUS, 0, 0)

    def _to_screen(self, x, y):
        ox, oy = client_origin_on_screen(self.hwnd)
        return ox + int(x), oy + int(y)

    def _place_cursor(self, x, y):
        sx, sy = self._to_screen(x, y)
        user32.SetCursorPos(sx, sy)
        # Posted too, for UI layers that do read the message.
        self._post(WM_SETCURSOR, self.hwnd, (WM_MOUSEMOVE << 16) | HTCLIENT)
        self._post(WM_MOUSEMOVE, 0, _lparam(x, y))

    # -- public API ---------------------------------------------------------
    def move(self, x, y):
        """Hover a point given in client coordinates."""
        self.claim_focus()
        self._place_cursor(x, y)

    def click(self, x, y, button="left"):
        """Click a point given in client coordinates."""
        down, up, flag = WM_LBUTTONDOWN, WM_LBUTTONUP, MK_LBUTTON
        if button == "right":
            down, up, flag = WM_RBUTTONDOWN, WM_RBUTTONUP, MK_RBUTTON
        pos = _lparam(int(x), int(y))
        origin = cursor_position() if self.restore_cursor else None

        self.claim_focus()
        self._place_cursor(x, y)
        time.sleep(self.settle)
        self._pause()

        self._post(down, flag, pos)
        time.sleep(random.uniform(0.05, 0.1))   # a human-length hold
        self._post(up, 0, pos)
        time.sleep(self.settle)                 # let the game read the release

        if origin is not None:
            user32.SetCursorPos(*origin)

    def press(self, key):
        """Tap a key. Focus elsewhere is unaffected."""
        vk = _vk_for(key)
        scan = user32.MapVirtualKeyW(ctypes.c_uint(vk), ctypes.c_uint(MAPVK_VK_TO_VSC))
        ext = 1 if vk in EXTENDED_KEYS else 0
        down = 1 | (scan << 16) | (ext << 24)
        up = down | (1 << 30) | (1 << 31)

        self.claim_focus()
        self._post(WM_KEYDOWN, vk, down)
        # Some Unity UI paths (text fields, confirm prompts) watch WM_CHAR.
        if 0x20 <= vk <= 0x7E or vk in (0x0D, 0x1B, 0x20, 0x09, 0x08):
            self._post(WM_CHAR, vk, down)
        time.sleep(random.uniform(0.03, 0.07))
        self._post(WM_KEYUP, vk, up)


class ForegroundInput:
    """The original approach: real mouse and keyboard, game in front.

    Input goes through PyAutoGUI's SendInput exactly as the first version of
    this project did, so nothing synthetic is posted at the window and the
    game's focus state is genuine.

    What is new is that the foreground is only *borrowed*. The agent still
    watches the game through background capture, so the window can sit behind
    your browser; when it needs to act it brings the game forward, acts, and
    puts your window straight back. That is roughly a fifth of a second per
    click rather than the game owning the screen the whole session.

    A real click goes wherever the cursor is, so if focus does not actually
    land on the game the action is abandoned rather than clicked blind into
    whatever you were using.
    """

    name = "foreground"

    def __init__(self, hwnd, delay_range=(0.1, 0.2), restore_cursor=True,
                 restore_focus=True, settle=0.18):
        import pyautogui   # only this mode needs the GUI stack
        self._gui = pyautogui
        self._gui.FAILSAFE = False
        self._gui.PAUSE = 0
        self.hwnd = hwnd
        self.delay_range = delay_range
        self.restore_cursor = restore_cursor
        self.restore_focus = restore_focus
        # How long to let the window actually come forward before acting.
        self.settle = settle
        self.skipped = 0

    def _pause(self):
        time.sleep(random.uniform(*self.delay_range))

    def _to_screen(self, x, y):
        ox, oy = client_origin_on_screen(self.hwnd)
        return ox + int(x), oy + int(y)

    # -- focus ---------------------------------------------------------------
    def _wait_for_foreground(self, hwnd, deadline):
        """Wait until `hwnd` is genuinely the foreground window."""
        while time.monotonic() < deadline:
            if user32.GetForegroundWindow() == hwnd:
                return True
            time.sleep(0.02)
        return user32.GetForegroundWindow() == hwnd

    def _activate(self, hwnd):
        """Bring a window forward, working around the foreground lock.

        Windows refuses SetForegroundWindow from a process the user has not
        interacted with recently, which affects giving your window back just
        as much as taking the game. Briefly attaching to the current
        foreground thread's input queue lifts that restriction; it is ordinary
        window management and touches no process memory.
        """
        if user32.GetForegroundWindow() == hwnd:
            return True
        user32.SetForegroundWindow(wt.HWND(hwnd))
        if self._wait_for_foreground(hwnd, time.monotonic() + 0.3):
            return True

        ours = winapi.current_thread_id()
        theirs = winapi.window_thread_id(user32.GetForegroundWindow())
        if theirs and theirs != ours:
            user32.AttachThreadInput(ours, theirs, True)
            try:
                user32.SetForegroundWindow(wt.HWND(hwnd))
                user32.BringWindowToTop(wt.HWND(hwnd))
            finally:
                user32.AttachThreadInput(ours, theirs, False)
        return self._wait_for_foreground(hwnd, time.monotonic() + 0.4)

    def _borrow(self):
        """Take the foreground. Returns (ok, window_to_restore, cursor)."""
        previous = user32.GetForegroundWindow()
        cursor = cursor_position() if self.restore_cursor else None
        if previous == self.hwnd:
            previous = None
        ok = self._activate(self.hwnd)
        if ok:
            time.sleep(self.settle)
        return ok, previous, cursor

    def _give_back(self, previous, cursor):
        if cursor is not None:
            user32.SetCursorPos(*cursor)
        if self.restore_focus and previous and user32.IsWindow(previous):
            self._activate(previous)

    def _abandon(self, what):
        self.skipped += 1
        print(f"  skipped {what}: could not bring the game forward "
              f"(nothing was clicked)")

    def claim_focus(self):
        self._activate(self.hwnd)

    # -- public API ----------------------------------------------------------
    def move(self, x, y):
        ok, previous, cursor = self._borrow()
        if not ok:
            self._abandon("move")
            return
        try:
            self._gui.moveTo(*self._to_screen(x, y))
        finally:
            self._give_back(previous, cursor)

    def click(self, x, y, button="left"):
        ok, previous, cursor = self._borrow()
        if not ok:
            self._abandon(f"click at ({int(x)},{int(y)})")
            return
        try:
            # Never send a real click unless the game truly has the foreground.
            if user32.GetForegroundWindow() != self.hwnd:
                self._abandon(f"click at ({int(x)},{int(y)})")
                return
            self._pause()
            self._gui.click(*self._to_screen(x, y), button=button)
            time.sleep(0.05)
        finally:
            self._give_back(previous, cursor)

    def press(self, key):
        ok, previous, cursor = self._borrow()
        if not ok:
            self._abandon(f"key {key!r}")
            return
        try:
            if user32.GetForegroundWindow() != self.hwnd:
                self._abandon(f"key {key!r}")
                return
            self._gui.press(key)
            time.sleep(0.05)
        finally:
            self._give_back(previous, cursor)


def make_input(hwnd, mode="background", delay_range=(0.1, 0.2),
               restore_cursor=True, restore_focus=True):
    """Build the input backend for `mode`.

    background -- posts input at the window; your focus is never taken.
    foreground -- real SendInput like the original version, borrowing the
                  foreground for each action and handing it back.
    """
    if mode == "foreground":
        return ForegroundInput(hwnd, delay_range=delay_range,
                               restore_cursor=restore_cursor,
                               restore_focus=restore_focus)
    return BackgroundInput(hwnd, delay_range=delay_range,
                           restore_cursor=restore_cursor)
