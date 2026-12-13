# Limbus auto-battle agent

Plays Limbus Company while you use the computer for something else. The game
window stays open but can sit behind your browser; it never has to be the
window you are looking at.

```powershell
python main.py
```

Alt-tab away once it starts. `Ctrl+C` in the terminal stops it.

## Why the obvious approach does not work

The first version used `pyautogui`, which screenshots whatever is on top of
the screen and clicks wherever the mouse happens to be. Both halves break the
moment you alt-tab. Replacing them took two separate fixes, because the
capture problem and the input problem have different causes.

### Capture: GDI cannot see a Unity window

`BitBlt` and `PrintWindow` are the usual ways to grab one window's pixels.
Measured against the real game, every one of them returns a pure black frame:

| method | result |
| --- | --- |
| `BitBlt` | all pixels zero |
| `PrintWindow` | all pixels zero |
| `PrintWindow` + `PW_RENDERFULLCONTENT` | all pixels zero |

The game renders through a DirectX swap chain that GDI has no access to.

The fix is the **Windows Graphics Capture** API — the same thing OBS uses for
its window capture. It pulls frames from the desktop compositor, so it works
on GPU-rendered windows and keeps working when the window is completely
covered. `wgc_capture.py` implements it directly on `ctypes`, so there is no
extra package to install.

### Input: Unity ignores both posted messages and the real cursor

Posting `WM_MOUSEMOVE` and `WM_LBUTTONDOWN` at the window is the standard
background-input trick. Limbus ignores it. Moving the real cursor over a
button while the window is unfocused does nothing either.

The reason is that Unity reads its mouse position by polling `GetCursorPos`
rather than from the message, **and** it drops mouse input entirely while it
believes it is unfocused. Measured on the Drive button, as the average pixel
change over the button's area:

| what was tried | reaction |
| --- | --- |
| posted `WM_MOUSEMOVE`, window unfocused | 0.003 — nothing |
| real cursor moved onto it, window unfocused | 0.000 — nothing |
| real cursor, window genuinely focused | 7.14 — highlight appears |
| **real cursor + spoofed focus messages, unfocused** | **7.14 — identical** |

So the working recipe is to post the activation messages Unity listens for
(`WM_ACTIVATEAPP`, `WM_NCACTIVATE`, `WM_ACTIVATE`, `WM_SETFOCUS`), which flips
its internal "focused" flag without Windows actually changing the foreground
window, then put the real cursor on the target and post the button event.
That is what `bg_input.py` does. A click sent this way navigates the game's
menus with the window sitting behind another application.

## What this costs you

- **The mouse pointer is borrowed for about a tenth of a second per click**,
  then put straight back where it was. Clicks happen every few seconds at
  most, but if you are dragging something at that exact moment it will
  interfere. `--no-restore-cursor` leaves the pointer at the click point.
- **Keyboard focus is never taken.** Whatever you are typing in keeps it.
- **The window must not be minimized.** The compositor has nothing to hand
  over for a minimized window. Covered by other windows is fine; minimized is
  not. The agent says so and waits rather than clicking blindly.
- **Don't resize the game window.** The templates in `templates/` were cropped
  at the current client size (1920x1171) and matching is not scale-invariant.

## Checking it works

```powershell
python main.py --probe
```

Reports the window it found, whether capture returns real pixels, whether the
game is still rendering in the background, and how strongly every template
matches the current screen. Sends no input. Writes `probe_frame.png` so you
can see exactly what the agent sees.

```powershell
python main.py --hover-test 1584 1059
```

Proves background input reaches the game. It parks the cursor away from that
point, measures how much the area changes on its own, hovers it, and measures
again. Pick a point on a button that is not already selected. No click is sent.

```powershell
python main.py --dry-run
```

Runs the real loop and prints what it would click, without sending anything.

## Options

| flag | meaning |
| --- | --- |
| `--mode foreground` | old behaviour: bring the game to the front and drive the real mouse |
| `--interval 2.0` | seconds between scans |
| `--dry-run` | match and report, send no input |
| `--probe` | diagnose capture and matching, then exit |
| `--hover-test X Y` | check that background input reaches the game |
| `--no-restore-cursor` | leave the pointer at the click point |
| `--show-cursor` | include the mouse cursor in captured frames |
| `--border` | keep the capture highlight drawn around the window |
| `--window-title`, `--window-class`, `--exe` | how to find the window |

`--mode foreground` is the fallback if a future game update stops honouring
the spoofed focus messages. It always works, but it takes the machine over.

## Layout

| file | role |
| --- | --- |
| `main.py` | the agent loop, CLI, probe and hover test |
| `wgc_capture.py` | Windows Graphics Capture, via `ctypes` |
| `bg_input.py` | background clicks and keys, plus the foreground fallback |
| `vision.py` | template matching on a captured frame |
| `winapi.py` | window lookup and geometry helpers |

All coordinates in the codebase are relative to the game's **client area**, not
the screen, so they stay correct wherever the window is.

Matching deliberately uses the same maths as `pyscreeze` (`TM_CCOEFF_NORMED`,
alpha discarded), so the confidence thresholds tuned for the original version
carry over unchanged.

## Requirements

Windows 10 1903 or newer. Background mode needs only `opencv-python` and
`numpy`; `PyAutoGUI` is imported solely by `--mode foreground`.
