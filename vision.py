"""Template matching against a captured frame.

Replaces pyautogui/pyscreeze's locateOnScreen, which can only ever look at
whatever is on top of the screen. The matching maths is deliberately the same
as pyscreeze's (TM_CCOEFF_NORMED over BGR or grayscale, alpha discarded), so
the confidence values already tuned for this project carry over unchanged.

Every coordinate here is relative to the game window's client area.
"""
import os

import cv2
import numpy as np

_cache = {}


class Match:
    """One template hit."""

    __slots__ = ("x", "y", "width", "height", "confidence", "name")

    def __init__(self, x, y, width, height, confidence, name=""):
        self.x, self.y = int(x), int(y)
        self.width, self.height = int(width), int(height)
        self.confidence = float(confidence)
        self.name = name

    @property
    def center(self):
        return self.x + self.width // 2, self.y + self.height // 2

    def __repr__(self):
        cx, cy = self.center
        return f"<Match {self.name} at ({cx},{cy}) conf={self.confidence:.3f}>"


def load_template(path, grayscale):
    """Load and cache a template, dropping any alpha channel."""
    key = (path, grayscale)
    if key in _cache:
        return _cache[key]
    if not os.path.exists(path):
        raise FileNotFoundError(f"template not found: {path}")
    image = cv2.imread(path, cv2.IMREAD_COLOR)   # drops alpha, like pyscreeze
    if image is None:
        raise ValueError(f"could not read template: {path}")
    if grayscale:
        image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    _cache[key] = image
    return image


def _prepare(frame, grayscale):
    if grayscale and frame.ndim == 3:
        return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return frame


def locate(frame, template_path, confidence=0.8, grayscale=True):
    """Best match for a template, or None below `confidence`."""
    template = load_template(template_path, grayscale)
    haystack = _prepare(frame, grayscale)
    if (haystack.shape[0] < template.shape[0]
            or haystack.shape[1] < template.shape[1]):
        return None
    result = cv2.matchTemplate(haystack, template, cv2.TM_CCOEFF_NORMED)
    _, best, _, loc = cv2.minMaxLoc(result)
    if best < confidence:
        return None
    name = os.path.splitext(os.path.basename(template_path))[0]
    return Match(loc[0], loc[1], template.shape[1], template.shape[0], best, name)


def locate_all(frame, template_path, confidence=0.8, grayscale=True,
               min_distance=30, limit=40):
    """Every distinct match, strongest first.

    Overlapping hits within `min_distance` pixels collapse to the best one,
    which matters for map nodes: one icon otherwise produces a cluster.
    """
    template = load_template(template_path, grayscale)
    haystack = _prepare(frame, grayscale)
    if (haystack.shape[0] < template.shape[0]
            or haystack.shape[1] < template.shape[1]):
        return []
    result = cv2.matchTemplate(haystack, template, cv2.TM_CCOEFF_NORMED)
    ys, xs = np.where(result >= confidence)
    if len(xs) == 0:
        return []

    scores = result[ys, xs]
    order = np.argsort(-scores)
    name = os.path.splitext(os.path.basename(template_path))[0]
    height, width = template.shape[:2]

    kept = []
    for index in order:
        x, y, score = int(xs[index]), int(ys[index]), float(scores[index])
        cx, cy = x + width // 2, y + height // 2
        if any(abs(cx - kx) < min_distance and abs(cy - ky) < min_distance
               for kx, ky in kept):
            continue
        kept.append((cx, cy))
        yield_match = Match(x, y, width, height, score, name)
        if len(kept) >= limit:
            yield yield_match
            return
        yield yield_match


def best_confidence(frame, template_path, grayscale=True):
    """Peak match score, for diagnostics and threshold tuning."""
    template = load_template(template_path, grayscale)
    haystack = _prepare(frame, grayscale)
    if (haystack.shape[0] < template.shape[0]
            or haystack.shape[1] < template.shape[1]):
        return 0.0
    result = cv2.matchTemplate(haystack, template, cv2.TM_CCOEFF_NORMED)
    return float(result.max())
