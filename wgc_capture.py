"""Windows Graphics Capture backend.

Captures a single window through the desktop compositor. Unlike BitBlt or
PrintWindow this works on GPU-rendered (DirectX/Unity) windows and keeps
working while the window sits behind other windows -- which is what lets the
agent run while the game is alt-tabbed.

The one hard requirement is that the window must not be *minimized*; a
minimized window has nothing for the compositor to hand over.

Implemented straight on top of ctypes so the project needs no extra packages.
Requires Windows 10 1903 or newer.
"""
import ctypes
import ctypes.wintypes as wt
import time

import numpy as np

from winapi import (GUID, com_call, com_hr, com_query, com_release,
                    client_origin_on_screen, client_size,
                    extended_frame_bounds, is_minimized)

combase = ctypes.WinDLL("combase", use_last_error=True)
d3d11 = ctypes.WinDLL("d3d11", use_last_error=True)

# --- interface ids ---------------------------------------------------------
IID_GRAPHICS_CAPTURE_ITEM_INTEROP = "3628E81B-3CAC-4C60-B7F4-23CE0E0C3356"
IID_GRAPHICS_CAPTURE_ITEM = "79C3F95B-31F7-4EC2-A464-632EF5D30760"
IID_FRAME_POOL_STATICS2 = "589B103F-6BBC-5DF5-A991-02E28B3B66D5"
IID_CAPTURE_SESSION2 = "2C39AE40-7D2E-5044-804E-8B6799D4CF9E"
IID_CAPTURE_SESSION3 = "F2CDD966-22AE-5EA1-9596-3A289344C3BE"
IID_DXGI_INTERFACE_ACCESS = "A9B3D012-3DF2-4EE3-B8D1-8695F457D3C1"
IID_D3D11_TEXTURE2D = "6F15AAF2-D208-4E89-9AB4-489535D34F9C"
IID_DXGI_DEVICE = "54EC77FA-1377-44E6-8C32-88FD5F44C84C"

CLASS_CAPTURE_ITEM = "Windows.Graphics.Capture.GraphicsCaptureItem"
CLASS_FRAME_POOL = "Windows.Graphics.Capture.Direct3D11CaptureFramePool"

# vtable slots (IInspectable interfaces start their own methods at 6)
VT_QUERY_INTERFACE = 0
VT_INTEROP_CREATE_FOR_WINDOW = 3
VT_ITEM_GET_SIZE = 7
VT_POOL_RECREATE = 6
VT_POOL_TRY_GET_NEXT_FRAME = 7
VT_POOL_CREATE_CAPTURE_SESSION = 10
VT_SESSION_START_CAPTURE = 6
VT_SESSION_PUT_CURSOR_ENABLED = 7
VT_SESSION_PUT_BORDER_REQUIRED = 7
VT_FRAME_GET_SURFACE = 6
VT_FRAME_GET_CONTENT_SIZE = 8
VT_DXGI_ACCESS_GET_INTERFACE = 3
VT_STATICS2_CREATE_FREE_THREADED = 6
VT_DEVICE_CREATE_TEXTURE2D = 5
VT_CONTEXT_MAP = 14
VT_CONTEXT_UNMAP = 15
VT_CONTEXT_COPY_RESOURCE = 47
VT_TEXTURE_GET_DESC = 10

DXGI_FORMAT_B8G8R8A8_UNORM = 87
D3D11_USAGE_STAGING = 3
D3D11_CPU_ACCESS_READ = 0x20000
D3D11_MAP_READ = 1
D3D11_SDK_VERSION = 7
D3D_DRIVER_TYPE_HARDWARE = 1
D3D11_CREATE_DEVICE_BGRA_SUPPORT = 0x20
RO_INIT_MULTITHREADED = 1


class SizeInt32(ctypes.Structure):
    _fields_ = [("Width", ctypes.c_int32), ("Height", ctypes.c_int32)]


class SampleDesc(ctypes.Structure):
    _fields_ = [("Count", ctypes.c_uint32), ("Quality", ctypes.c_uint32)]


class Texture2DDesc(ctypes.Structure):
    _fields_ = [
        ("Width", ctypes.c_uint32), ("Height", ctypes.c_uint32),
        ("MipLevels", ctypes.c_uint32), ("ArraySize", ctypes.c_uint32),
        ("Format", ctypes.c_uint32), ("SampleDesc", SampleDesc),
        ("Usage", ctypes.c_uint32), ("BindFlags", ctypes.c_uint32),
        ("CPUAccessFlags", ctypes.c_uint32), ("MiscFlags", ctypes.c_uint32),
    ]


class MappedSubresource(ctypes.Structure):
    _fields_ = [("pData", ctypes.c_void_p), ("RowPitch", ctypes.c_uint32),
                ("DepthPitch", ctypes.c_uint32)]


_ro_initialized = False


def _ro_init():
    global _ro_initialized
    if _ro_initialized:
        return
    hr = combase.RoInitialize(ctypes.c_int(RO_INIT_MULTITHREADED))
    # RPC_E_CHANGED_MODE / S_FALSE mean someone already initialised it
    if hr < 0 and (hr & 0xFFFFFFFF) != 0x80010106:
        raise OSError(f"RoInitialize failed: 0x{hr & 0xFFFFFFFF:08X}")
    _ro_initialized = True


def _hstring(text):
    handle = ctypes.c_void_p()
    hr = combase.WindowsCreateString(ctypes.c_wchar_p(text), ctypes.c_uint32(len(text)),
                                     ctypes.byref(handle))
    if hr < 0:
        raise OSError(f"WindowsCreateString failed: 0x{hr & 0xFFFFFFFF:08X}")
    return handle


def _activation_factory(class_name, iid_str):
    _ro_init()
    name = _hstring(class_name)
    try:
        iid = GUID(iid_str)
        out = ctypes.c_void_p()
        hr = combase.RoGetActivationFactory(name, ctypes.byref(iid), ctypes.byref(out))
        if hr < 0:
            raise OSError(
                f"RoGetActivationFactory({class_name}) failed: 0x{hr & 0xFFFFFFFF:08X}")
        return out
    finally:
        combase.WindowsDeleteString(name)


class WindowCapture:
    """A live Graphics Capture session for one window.

    `grab()` returns the newest available frame as a BGR numpy array cropped to
    the window's client area, or None if no new frame has arrived yet.
    """

    def __init__(self, hwnd, include_cursor=False, draw_border=True):
        self.hwnd = hwnd
        self._device = None
        self._context = None
        self._item = None
        self._pool = None
        self._session = None
        self._staging = None
        self._staging_size = (0, 0)
        self._frame_size = (0, 0)
        self._last = None
        self._start(include_cursor, draw_border)

    # -- setup --------------------------------------------------------------
    def _start(self, include_cursor, draw_border):
        _ro_init()

        device = ctypes.c_void_p()
        context = ctypes.c_void_p()
        level = ctypes.c_uint32()
        hr = d3d11.D3D11CreateDevice(
            None, ctypes.c_int(D3D_DRIVER_TYPE_HARDWARE), None,
            ctypes.c_uint(D3D11_CREATE_DEVICE_BGRA_SUPPORT), None, ctypes.c_uint(0),
            ctypes.c_uint(D3D11_SDK_VERSION), ctypes.byref(device),
            ctypes.byref(level), ctypes.byref(context))
        if hr < 0:
            raise OSError(f"D3D11CreateDevice failed: 0x{hr & 0xFFFFFFFF:08X}")
        self._device, self._context = device, context

        dxgi_device = com_query(device, IID_DXGI_DEVICE)
        try:
            winrt_device = ctypes.c_void_p()
            hr = d3d11.CreateDirect3D11DeviceFromDXGIDevice(
                dxgi_device, ctypes.byref(winrt_device))
            if hr < 0:
                raise OSError(
                    f"CreateDirect3D11DeviceFromDXGIDevice failed: 0x{hr & 0xFFFFFFFF:08X}")
        finally:
            com_release(dxgi_device)
        self._winrt_device = winrt_device

        interop = _activation_factory(CLASS_CAPTURE_ITEM, IID_GRAPHICS_CAPTURE_ITEM_INTEROP)
        try:
            item_iid = GUID(IID_GRAPHICS_CAPTURE_ITEM)
            item = ctypes.c_void_p()
            com_hr(interop, VT_INTEROP_CREATE_FOR_WINDOW,
                   [wt.HWND, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
                   wt.HWND(self.hwnd), ctypes.byref(item_iid), ctypes.byref(item))
        finally:
            com_release(interop)
        self._item = item

        size = SizeInt32()
        com_hr(item, VT_ITEM_GET_SIZE, [ctypes.POINTER(SizeInt32)], ctypes.byref(size))
        self._frame_size = (size.Width, size.Height)

        statics = _activation_factory(CLASS_FRAME_POOL, IID_FRAME_POOL_STATICS2)
        try:
            pool = ctypes.c_void_p()
            com_hr(statics, VT_STATICS2_CREATE_FREE_THREADED,
                   [ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, SizeInt32,
                    ctypes.POINTER(ctypes.c_void_p)],
                   winrt_device, ctypes.c_int32(DXGI_FORMAT_B8G8R8A8_UNORM),
                   ctypes.c_int32(2), size, ctypes.byref(pool))
        finally:
            com_release(statics)
        self._pool = pool

        session = ctypes.c_void_p()
        com_hr(pool, VT_POOL_CREATE_CAPTURE_SESSION,
               [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
               item, ctypes.byref(session))
        self._session = session

        # Both are best-effort: older Windows builds lack these interfaces.
        if not include_cursor:
            self._try_session_flag(IID_CAPTURE_SESSION2, VT_SESSION_PUT_CURSOR_ENABLED, False)
        if not draw_border:
            self._try_session_flag(IID_CAPTURE_SESSION3, VT_SESSION_PUT_BORDER_REQUIRED, False)

        com_hr(session, VT_SESSION_START_CAPTURE, [])

    def _try_session_flag(self, iid, slot, value):
        try:
            iface = com_query(self._session, iid)
        except OSError:
            return
        try:
            com_call(iface, slot, ctypes.c_int32, [ctypes.c_byte],
                     ctypes.c_byte(1 if value else 0))
        except OSError:
            pass
        finally:
            com_release(iface)

    # -- capture ------------------------------------------------------------
    def _read_frame(self, frame):
        surface = ctypes.c_void_p()
        com_hr(frame, VT_FRAME_GET_SURFACE, [ctypes.POINTER(ctypes.c_void_p)],
               ctypes.byref(surface))
        try:
            access = com_query(surface, IID_DXGI_INTERFACE_ACCESS)
            try:
                tex_iid = GUID(IID_D3D11_TEXTURE2D)
                texture = ctypes.c_void_p()
                com_hr(access, VT_DXGI_ACCESS_GET_INTERFACE,
                       [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)],
                       ctypes.byref(tex_iid), ctypes.byref(texture))
            finally:
                com_release(access)
        finally:
            com_release(surface)

        try:
            desc = Texture2DDesc()
            com_call(texture, VT_TEXTURE_GET_DESC, None,
                     [ctypes.POINTER(Texture2DDesc)], ctypes.byref(desc))
            width, height = desc.Width, desc.Height
            self._ensure_staging(width, height)
            com_call(self._context, VT_CONTEXT_COPY_RESOURCE, None,
                     [ctypes.c_void_p, ctypes.c_void_p], self._staging, texture)

            mapped = MappedSubresource()
            com_hr(self._context, VT_CONTEXT_MAP,
                   [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                    ctypes.POINTER(MappedSubresource)],
                   self._staging, ctypes.c_uint32(0), ctypes.c_uint32(D3D11_MAP_READ),
                   ctypes.c_uint32(0), ctypes.byref(mapped))
            try:
                buf = (ctypes.c_ubyte * (mapped.RowPitch * height)).from_address(mapped.pData)
                arr = np.frombuffer(buf, dtype=np.uint8).reshape(height, mapped.RowPitch // 4, 4)
                # drop row padding and the alpha channel -> contiguous BGR
                return np.ascontiguousarray(arr[:, :width, :3])
            finally:
                com_call(self._context, VT_CONTEXT_UNMAP, None,
                         [ctypes.c_void_p, ctypes.c_uint32],
                         self._staging, ctypes.c_uint32(0))
        finally:
            com_release(texture)

    def _ensure_staging(self, width, height):
        if self._staging and self._staging_size == (width, height):
            return
        if self._staging:
            com_release(self._staging)
            self._staging = None
        desc = Texture2DDesc(
            Width=width, Height=height, MipLevels=1, ArraySize=1,
            Format=DXGI_FORMAT_B8G8R8A8_UNORM, SampleDesc=SampleDesc(1, 0),
            Usage=D3D11_USAGE_STAGING, BindFlags=0,
            CPUAccessFlags=D3D11_CPU_ACCESS_READ, MiscFlags=0)
        staging = ctypes.c_void_p()
        com_hr(self._device, VT_DEVICE_CREATE_TEXTURE2D,
               [ctypes.POINTER(Texture2DDesc), ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p)],
               ctypes.byref(desc), None, ctypes.byref(staging))
        self._staging = staging
        self._staging_size = (width, height)

    def grab_raw(self):
        """Newest frame of the whole window, or None if none is queued."""
        newest = None
        # Drain the pool so we act on the current screen, not a stale frame.
        while True:
            frame = ctypes.c_void_p()
            com_hr(self._pool, VT_POOL_TRY_GET_NEXT_FRAME,
                   [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(frame))
            if not frame.value:
                break
            try:
                newest = self._read_frame(frame)
            finally:
                com_release(frame)
        if newest is not None:
            self._last = newest
        return newest

    def grab(self, timeout=1.0, allow_stale=True):
        """Newest frame cropped to the window's client area.

        Blocks up to `timeout` seconds waiting for a fresh frame. With
        `allow_stale` the previous frame is reused when the compositor has not
        produced a new one (a still screen produces no new frames).
        """
        if is_minimized(self.hwnd):
            raise WindowMinimized(
                "the game window is minimized; Graphics Capture needs it "
                "restored (it may sit behind other windows, just not minimized)")
        deadline = time.monotonic() + timeout
        frame = self.grab_raw()
        while frame is None and time.monotonic() < deadline:
            time.sleep(0.01)
            frame = self.grab_raw()
        if frame is None:
            frame = self._last if allow_stale else None
        if frame is None:
            return None
        return self._crop_to_client(frame)

    def _crop_to_client(self, frame):
        bounds = extended_frame_bounds(self.hwnd)
        cx, cy = client_origin_on_screen(self.hwnd)
        cw, ch = client_size(self.hwnd)
        if bounds is None or cw == 0 or ch == 0:
            return frame
        off_x, off_y = cx - bounds[0], cy - bounds[1]
        off_x, off_y = max(0, off_x), max(0, off_y)
        cropped = frame[off_y:off_y + ch, off_x:off_x + cw]
        return cropped if cropped.size else frame

    def close(self):
        for ptr in (self._staging, self._session, self._pool, self._item,
                    getattr(self, "_winrt_device", None), self._context, self._device):
            com_release(ptr)
        self._staging = self._session = self._pool = self._item = None
        self._context = self._device = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class WindowMinimized(RuntimeError):
    """Raised when the target window is minimized and so cannot be captured."""
