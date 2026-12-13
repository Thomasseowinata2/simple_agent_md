"""Limbus Company auto-battle agent.

Runs while the game is alt-tabbed. The game window has to stay open and
un-minimized, but it can sit behind your browser -- it never needs to be the
window you are looking at.

    python main.py                 play, with the game in the background
    python main.py --probe         check capture and matching, touch nothing
    python main.py --dry-run       report what it would click, click nothing
    python main.py --hover-test X Y   prove background input reaches the game
    python main.py --mode foreground  old behaviour: take over the real mouse

See README.md for how the background mode works and what it costs.
"""
import argparse
import sys
import time

import cv2

import vision
import winapi
from bg_input import make_input
from wgc_capture import WindowCapture, WindowMinimized

CONFIDENCE = 0.8
NODE_CONFIDENCE = 0.45
CARD_CONFIDENCE = 0.7
CYCLE_DELAY = 2.0

TEMPLATES = {
    "enter": "templates/btn_enter.png",
    "to_battle": "templates/btn_to_battle.png",
    "battle_indicator": "templates/battle_indicator.png",
    "confirm": "templates/btn_confirm.png",
}
CARD_IMAGES = [f"templates/card_{n}.png" for n in (1, 2, 3, 4)]
NODE_IMAGES = (["templates/node_boss.png"]
               + [f"templates/node_elite{s}.png" for s in ("", "_2", "_3", "_4")]
               + ["templates/node_sword.png", "templates/node_chest.png"])


class Agent:
    def __init__(self, capture, inputs, dry_run=False):
        self.capture = capture
        self.inputs = inputs
        self.dry_run = dry_run
        self.frame = None

    # -- helpers ------------------------------------------------------------
    def refresh(self):
        self.frame = self.capture.grab(timeout=2.0)
        return self.frame is not None

    def click(self, match, what):
        x, y = match.center
        if self.dry_run:
            print(f"  [dry run] would click {what} at ({x},{y}) "
                  f"conf={match.confidence:.2f}")
            return
        self.inputs.click(x, y)
        print(f"  {what} at ({x},{y}) conf={match.confidence:.2f}")

    def find(self, path, confidence=CONFIDENCE, grayscale=True):
        return vision.locate(self.frame, path, confidence, grayscale)

    def find_and_click(self, path, what, confidence=CONFIDENCE, grayscale=True):
        match = self.find(path, confidence, grayscale)
        if match is None:
            return False
        self.click(match, what)
        return True

    # -- states -------------------------------------------------------------
    def in_battle(self):
        return self.find(TEMPLATES["battle_indicator"], 0.8, grayscale=False) is not None

    def run_battle_turn(self):
        if self.dry_run:
            print("  [dry run] would press P then Enter")
            return
        self.inputs.press("p")
        time.sleep(0.15)
        self.inputs.press("enter")
        print("  in battle: pressed P + Enter")

    def take_reward_card(self):
        for card in CARD_IMAGES:
            match = self.find(card, CARD_CONFIDENCE)
            if match is None:
                continue
            self.click(match, "picked reward card")
            time.sleep(1.0)
            if self.refresh():
                self.find_and_click(TEMPLATES["confirm"], "confirmed reward")
            return True
        return False

    def hunt_map_node(self):
        """Click candidate nodes until one opens a panel with Enter on it."""
        for node_image in NODE_IMAGES:
            matches = list(vision.locate_all(self.frame, node_image,
                                             NODE_CONFIDENCE, grayscale=True))
            for match in matches:
                x, y = match.center
                if self.dry_run:
                    print(f"  [dry run] would test node {match.name} at ({x},{y}) "
                          f"conf={match.confidence:.2f}")
                    continue
                self.inputs.click(x, y)
                print(f"  testing node {match.name} at ({x},{y})")
                time.sleep(1.5)          # the side panel slides in
                if not self.refresh():
                    continue
                enter = self.find(TEMPLATES["enter"], 0.8)
                if enter is not None:
                    self.click(enter, "valid node, entered")
                    return True
        return False

    # -- loop ---------------------------------------------------------------
    def step(self):
        if not self.refresh():
            print("  no frame available yet")
            return
        if self.in_battle():
            self.run_battle_turn()
        elif self.find_and_click(TEMPLATES["enter"], "clicked Enter"):
            pass
        elif self.find_and_click(TEMPLATES["to_battle"], "clicked To Battle"):
            pass
        elif self.take_reward_card():
            time.sleep(2.0)
        else:
            self.hunt_map_node()


def resolve_window(args):
    hwnd = winapi.find_window(args.window_title, class_name=args.window_class,
                              exe=args.exe)
    if hwnd is None:
        hwnd = winapi.find_window(args.window_title)
    if hwnd is None:
        print(f"Could not find a window for {args.window_title!r}. "
              "Is the game running?", file=sys.stderr)
        print("\nVisible windows:", file=sys.stderr)
        for h, title, cls in winapi.list_windows():
            print(f"  {h:>10}  {cls:<28} {title[:60]!r}", file=sys.stderr)
        sys.exit(1)
    return hwnd


def probe(hwnd, capture):
    import numpy as np
    print(f"window      : hwnd={hwnd} class={winapi.window_class(hwnd)!r}")
    print(f"title       : {winapi.window_title(hwnd)!r}")
    print(f"client size : {winapi.client_size(hwnd)}  origin on screen "
          f"{winapi.client_origin_on_screen(hwnd)}")
    focused = winapi.user32.GetForegroundWindow() == hwnd
    print(f"minimized   : {winapi.is_minimized(hwnd)}")
    print(f"focused     : {focused}"
          + ("" if focused else "   <- good, this is the case that has to work"))

    try:
        first = capture.grab(timeout=3.0)
    except WindowMinimized as error:
        print(f"capture     : FAILED - {error}")
        return
    if first is None:
        print("capture     : FAILED - no frame")
        return
    print(f"capture     : OK {first.shape[1]}x{first.shape[0]}, "
          f"mean brightness {first.mean():.1f}")
    if first.mean() < 1.0:
        print("              frame is black; the window is probably minimized")

    time.sleep(1.5)
    second = capture.grab(timeout=3.0)
    diff = float(np.abs(first.astype(int) - second.astype(int)).mean())
    print(f"still alive : frame-to-frame diff {diff:.3f}"
          + ("  (game is rendering)" if diff > 0.05 else
             "  (static screen, or the game is paused)"))

    path = "probe_frame.png"
    cv2.imwrite(path, second)
    print(f"saved frame : {path}")

    print("\ntemplate scores on the current screen:")
    for name, path in sorted(TEMPLATES.items()):
        print(f"  {name:<18} {vision.best_confidence(second, path):.3f}")
    for path in CARD_IMAGES + NODE_IMAGES:
        label = path.split("/")[-1].replace(".png", "")
        print(f"  {label:<18} {vision.best_confidence(second, path):.3f}")


def hover_test(hwnd, capture, inputs, x, y, radius=70):
    """Non-destructive proof that background input reaches the game.

    Parks the cursor away from `x, y`, measures how much that area changes on
    its own, then hovers it and measures again. No click is ever sent.
    """
    import numpy as np
    if winapi.user32.GetForegroundWindow() == hwnd:
        print("The game is in the foreground, so this would not prove anything.")
        print("Click another window first, then run the test again.")
        return

    try:
        if capture.grab(timeout=3.0) is None:
            print("No frame available from the game window.")
            return
    except WindowMinimized as error:
        print(f"Cannot run the test: {error}")
        return

    width, height = winapi.client_size(hwnd)
    x0, x1 = max(0, x - radius), min(width, x + radius)
    y0, y1 = max(0, y - radius), min(height, y + radius)

    def region():
        time.sleep(0.5)
        frame = capture.grab(timeout=2.0)
        if frame is None:
            raise RuntimeError("no frame available from the game window")
        return frame[y0:y1, x0:x1].astype(np.int32)

    inputs.move(20, 20)
    time.sleep(0.8)
    base, base2 = region(), region()
    noise = float(np.abs(base - base2).mean())

    inputs.move(x, y)
    time.sleep(0.9)
    delta = float(np.abs(base2 - region()).mean())

    inputs.move(20, 20)
    print(f"background hover test at ({x},{y})")
    print(f"  idle noise in that area : {noise:.4f}")
    print(f"  change while hovering   : {delta:.4f}")
    if delta > max(3 * noise, 1.0):
        print("  => the game reacted while unfocused. Background input works.")
    else:
        print("  => no reaction. Either nothing hoverable is at that point,")
        print("     or this game needs --mode foreground.")


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--window-title", default="LimbusCompany")
    parser.add_argument("--window-class", default="UnityWndClass")
    parser.add_argument("--exe", default=None,
                        help="also match the executable name; off by default "
                             "because it opens a handle to the game process, "
                             "which window class and title make unnecessary")
    parser.add_argument("--mode", choices=("background", "foreground"),
                        default="background",
                        help="background: input is posted at the window and "
                             "your focus is never taken (default). foreground: "
                             "real mouse and keyboard exactly like the original "
                             "version, borrowing the foreground per action and "
                             "handing it straight back")
    parser.add_argument("--interval", type=float, default=CYCLE_DELAY,
                        help="seconds between scans (default: %(default)s)")
    parser.add_argument("--dry-run", action="store_true",
                        help="report matches without sending any input")
    parser.add_argument("--probe", action="store_true",
                        help="diagnose capture and matching, then exit")
    parser.add_argument("--hover-test", nargs=2, type=int, metavar=("X", "Y"),
                        help="check that background input reaches the game")
    parser.add_argument("--no-restore-cursor", action="store_true",
                        help="leave the cursor at the click point")
    parser.add_argument("--no-restore-focus", action="store_true",
                        help="foreground mode: keep the game in front after "
                             "acting instead of giving your window back")
    parser.add_argument("--show-cursor", action="store_true",
                        help="include the mouse cursor in captured frames")
    parser.add_argument("--border", action="store_true",
                        help="keep the capture highlight around the window")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    # Other windows' titles are arbitrary text and get printed in diagnostics.
    # A legacy console codepage raises UnicodeEncodeError on anything outside
    # it, which would otherwise crash the window listing when the game is not
    # running -- exactly when that listing is wanted.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    winapi.enable_dpi_awareness()
    hwnd = resolve_window(args)

    try:
        capture = WindowCapture(hwnd, include_cursor=args.show_cursor,
                                draw_border=args.border)
    except OSError as error:
        print(f"Could not start Graphics Capture: {error}", file=sys.stderr)
        print("Windows 10 1903 or newer is required.", file=sys.stderr)
        return 1

    inputs = make_input(hwnd, mode=args.mode,
                        restore_cursor=not args.no_restore_cursor,
                        restore_focus=not args.no_restore_focus)
    try:
        if args.probe:
            probe(hwnd, capture)
            return 0
        if args.hover_test:
            hover_test(hwnd, capture, inputs, *args.hover_test)
            return 0

        agent = Agent(capture, inputs, dry_run=args.dry_run)
        print("Limbus auto-battle agent")
        print(f"  window  : hwnd {hwnd} ({winapi.client_size(hwnd)[0]}x"
              f"{winapi.client_size(hwnd)[1]})")
        if inputs.name == "background":
            detail = ("  (posted at the window; your focus is never taken, "
                      "the cursor is borrowed for ~0.1s per click)")
        elif args.no_restore_focus:
            detail = "  (real input; the game is brought to the front and kept there)"
        else:
            detail = ("  (real input, as the original version sent it; the game "
                      "is brought forward for about half a second per action, "
                      "then your window is handed back)")
        print(f"  input   : {inputs.name}{detail}")
        if args.dry_run:
            print("  dry run : no input will be sent")
        print("  Alt-tab away freely. Keep the window open and not minimized.")
        print("  Ctrl+C here to stop.\n")
        time.sleep(3)

        while True:
            if not winapi.user32.IsWindow(hwnd):
                print("The game window has closed. Stopping.")
                return 0
            try:
                agent.step()
            except WindowMinimized as error:
                print(f"  paused: {error}")
                time.sleep(3)
            except OSError as error:
                # The capture session dies with the window; say so plainly
                # rather than spewing HRESULTs every two seconds.
                if not winapi.user32.IsWindow(hwnd):
                    print("The game window has closed. Stopping.")
                    return 0
                print(f"  capture error: {error}")
                time.sleep(3)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0
    finally:
        capture.close()


if __name__ == "__main__":
    sys.exit(main())
