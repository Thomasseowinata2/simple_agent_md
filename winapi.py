"""Thin ctypes layer over the Win32 / WinRT calls the agent needs.

Kept dependency-free on purpose: everything here ships with Windows.
"""
import ctypes
import ctypes.wintypes as wt

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)


def enable_dpi_awareness():
    """Report true pixels instead of virtualised ones on scaled displays."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


# --- GUIDs -----------------------------------------------------------------

class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    def __init__(self, text=None):
        super().__init__()
        if text is None:
            return
        text = text.strip("{}")
        parts = text.split("-")
        self.Data1 = int(parts[0], 16)
        self.Data2 = int(parts[1], 16)
        self.Data3 = int(parts[2], 16)
        rest = bytes.fromhex(parts[3] + parts[4])
        self.Data4 = (ctypes.c_ubyte * 8)(*rest)


# --- COM vtable helper -----------------------------------------------------

def com_call(ptr, index, restype, argtypes, *args):
    """Invoke method `index` of the COM vtable behind `ptr`."""
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(vtable[index])(ptr, *args)


def com_hr(ptr, index, argtypes, *args):
    """Same as com_call but raises on a failed HRESULT."""
    hr = com_call(ptr, index, ctypes.c_int32, argtypes, *args)
    if hr < 0:
        raise OSError(f"COM call (vtable index {index}) failed: 0x{hr & 0xFFFFFFFF:08X}")
    return hr


def com_query(ptr, iid_str):
    """QueryInterface, returning a new raw pointer."""
    iid = GUID(iid_str)
    out = ctypes.c_void_p()
    com_hr(ptr, 0, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
           ctypes.byref(iid), ctypes.byref(out))
    return out


def com_release(ptr):
    if ptr and getattr(ptr, "value", ptr):
        com_call(ptr, 2, ctypes.c_uint32, [])


# --- window enumeration ----------------------------------------------------

_ENUM_PROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

GWL_STYLE = -16
WS_VISIBLE = 0x10000000
DWMWA_EXTENDED_FRAME_BOUNDS = 9


def window_title(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def window_class(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def process_name(hwnd):
    """Executable name of the process owning `hwnd`, lowercased.

    Opt-in only, and not used unless you pass --exe. It is the one call in
    this project that touches the game *process* rather than just its window,
    so it is kept off the default path. The access right requested is
    PROCESS_QUERY_LIMITED_INFORMATION, which cannot read process memory --
    that would need PROCESS_VM_READ, which is never requested anywhere here.
    Matching on window class plus title is enough to identify the window.
    """
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return buf.value.rsplit("\\", 1)[-1].lower()
    finally:
        kernel32.CloseHandle(handle)


def list_windows():
    """Every visible top-level window as (hwnd, title, class_name)."""
    found = []

    def callback(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            title = window_title(hwnd)
            if title:
                found.append((hwnd, title, window_class(hwnd)))
        return True

    user32.EnumWindows(_ENUM_PROC(callback), 0)
    return found


def find_window(title=None, class_name=None, exe=None):
    """Locate a window, preferring precise matches over loose ones.

    Matching a game window by title substring alone is unreliable -- a browser
    tab about the game will happily match first. So candidates are scored:
    an executable match beats a class match, which beats an exact title, which
    beats a substring. `exe` and `class_name` act as hard filters.

    `exe` is optional and off by default, because checking it means opening a
    handle to the game process. Window class plus title identifies the window
    on its own; leave `exe` unset and nothing but window metadata is read.
    """
    needle = (title or "").lower()
    best, best_score = None, -1
    for hwnd, win_title, cls in list_windows():
        if class_name and cls != class_name:
            continue
        exe_name = process_name(hwnd) if exe else ""
        if exe and exe_name != exe.lower():
            continue
        score = 0
        if exe:
            score += 8
        if class_name:
            score += 4
        if needle:
            if win_title.lower() == needle:
                score += 2
            elif needle in win_title.lower():
                score += 1
            else:
                continue
        if score > best_score:
            best, best_score = hwnd, score
    return best


def current_thread_id():
    return ctypes.WinDLL("kernel32", use_last_error=True).GetCurrentThreadId()


def window_thread_id(hwnd):
    return user32.GetWindowThreadProcessId(hwnd, None)


def is_minimized(hwnd):
    return bool(user32.IsIconic(hwnd))


def client_size(hwnd):
    rect = wt.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    return rect.right, rect.bottom


def client_origin_on_screen(hwnd):
    point = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(point))
    return point.x, point.y


def extended_frame_bounds(hwnd):
    """The DWM frame rect, which is the origin of a Graphics Capture frame."""
    rect = wt.RECT()
    hr = dwmapi.DwmGetWindowAttribute(
        wt.HWND(hwnd), ctypes.c_uint(DWMWA_EXTENDED_FRAME_BOUNDS),
        ctypes.byref(rect), ctypes.c_uint(ctypes.sizeof(rect)))
    if hr != 0:
        return None
    return rect.left, rect.top, rect.right, rect.bottom
