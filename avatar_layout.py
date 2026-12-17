"""Group placement and collision-aware native desktop shortcuts."""
import ctypes as C
from ctypes import wintypes as W
import queue
import threading
import os
import sys
from itertools import chain


PLACEMENT_CYCLE = ('top', 'left', 'bottom', 'right')
PLACEMENTS = [('top', 'Arriba centro'), ('left', 'Izquierda centro'),
              ('bottom', 'Abajo centro'), ('right', 'Derecha centro')]


def cycle_position(current, direction):
    index = PLACEMENT_CYCLE.index(current) if current in PLACEMENT_CYCLE else 0
    return PLACEMENT_CYCLE[(index + direction) % len(PLACEMENT_CYCLE)]


class _MonitorInfo(C.Structure):
    _fields_ = [('size', W.DWORD), ('monitor', W.RECT), ('work', W.RECT), ('flags', W.DWORD)]


def place_companion(entry, x, y):
    """Keep the requested position available before Tk commits window geometry."""
    entry['position'] = (x, y)
    width, height = entry['size']
    geometry = f'{width}x{height}{x:+d}{y:+d}'
    if geometry != entry.get('geometry'):
        entry['window'].geometry(geometry)
        entry['geometry'] = geometry


def arrange(items, area, anchor='top', margin=12, gap=12):
    """Pack variable-size companions into centered rows or edge columns."""
    left, top, right, bottom = area
    horizontal = anchor in ('top', 'bottom')
    available = (right - left if horizontal else bottom - top) - 2 * margin
    lines = []
    current = []
    used = 0
    for ident, width, height in items:
        extent = width if horizontal else height
        if current and used + gap + extent > available:
            lines.append(current)
            current, used = [], 0
        used += (gap if current else 0) + extent
        current.append((ident, width, height))
    if current:
        lines.append(current)
    positions = {}
    cross = bottom - margin if anchor == 'bottom' else top + margin if horizontal else right - margin if anchor == 'right' else left + margin
    for line in lines:
        length = sum(item[1 if horizontal else 2] for item in line) + gap * (len(line) - 1)
        along = (left + (right - left - length) // 2) if horizontal else (top + (bottom - top - length) // 2)
        thickness = max(item[2 if horizontal else 1] for item in line)
        for ident, width, height in line:
            x = along if horizontal else cross - width if anchor == 'right' else cross
            y = cross - height if anchor == 'bottom' else cross if horizontal else along
            positions[ident] = (x, y)
            along += (width if horizontal else height) + gap
        cross += thickness + gap if anchor in ('top', 'left') else -(thickness + gap)
    return positions


KEYS = [('top', 0x26, 'Up'), ('right', 0x27, 'Right'), ('left', 0x25, 'Left'),
        ('toggle_visibility', 0x0D, 'Enter'), ('observatory', 0x46, 'F')]


def menu_after(rectangles, area, anchor='top', size=36, gap=12):
    """Attach the control to a manually placed group without covering a companion."""
    left, top, right, bottom = area
    x, y, width, height = rectangles[-1]
    trailing = (x + width + gap, y + height - size if anchor == 'bottom' else y) if anchor in ('top', 'bottom') else (x + width - size if anchor == 'right' else x, y + height + gap)
    candidates = [trailing, (x - size - gap, y), (x, y - size - gap), (x + width + gap, y)]
    candidates = chain(candidates, ((cx, cy) for cy in range(top + gap, bottom - size, size + gap)
                                   for cx in range(left + gap, right - size, size + gap)))
    for cx, cy in candidates:
        cx, cy = max(left, min(cx, right - size)), max(top, min(cy, bottom - size))
        if all(not (cx < ox + ow and cx + size > ox and cy < oy + oh and cy + size > oy)
               for ox, oy, ow, oh in rectangles):
            return cx, cy
    return left, top


# Independent groups: an occupied key falls back or fails only for its own group.
GROUPS = (('top', 'right', 'left'), ('toggle_visibility',), ('observatory',))


def register_available(register, unregister, altgr_text=lambda key: False):
    """Register each group with Ctrl+Alt, else Ctrl+Alt+Shift; return ``(held, labels)``.

    Windows reports AltGr as Ctrl+Alt, so Ctrl+Alt+key would swallow a character
    the keyboard layout types with AltGr+key (``[`` is AltGr+F on Hungarian).
    Such groups start directly with Ctrl+Alt+Shift.
    """
    held, labels = [], {}
    for group in GROUPS:
        keys = [(KEYS.index(entry), entry) for entry in KEYS if entry[0] in group]
        for modifiers, label in [(0x4003, 'Ctrl+Alt'), (0x4007, 'Ctrl+Alt+Shift')]:
            if modifiers == 0x4003 and any(altgr_text(key) for _, (_, key, _) in keys):
                continue
            taken = []
            for index, (_, key, _) in keys:
                ident = 0x7a10 + index
                if not register(ident, modifiers, key):
                    break
                taken.append(ident)
            if len(taken) == len(keys):
                held.extend(taken)
                labels.update({anchor: f'{label}+{name}' for _, (anchor, _, name) in keys})
                break
            for ident in taken:
                unregister(ident)
    return held, labels


def altgr_types_text(key):
    """Whether AltGr+key types a character in the current Windows keyboard layout."""
    try:
        user = C.WinDLL('user32')
        # Keyboard layout handles are pointer sized; never truncate them to int.
        user.GetKeyboardLayout.restype = W.HKL
        user.MapVirtualKeyExW.argtypes = [W.UINT, W.UINT, W.HKL]
        user.ToUnicodeEx.argtypes = [W.UINT, W.UINT, C.POINTER(C.c_ubyte), W.LPWSTR, C.c_int, W.UINT, W.HKL]
        state = (C.c_ubyte * 256)()
        for vk in (0x11, 0x12, 0xA2, 0xA5):  # Ctrl, Alt, left Ctrl, right Alt (AltGr)
            state[vk] = 0x80
        buffer = C.create_unicode_buffer(8)
        layout = user.GetKeyboardLayout(0)
        scan = user.MapVirtualKeyExW(key, 0, layout)
        # Flag 4: do not change the kernel keyboard state (dead keys stay intact).
        count = user.ToUnicodeEx(key, scan, state, buffer, len(buffer), 4, layout)
        return count > 0 and buffer.value[:1].isprintable()
    except (AttributeError, OSError):
        return False


class GlobalHotkeys:
    def __new__(cls):
        if sys.platform == 'linux':
            from linux_desktop import LinuxHotkeys
            return LinuxHotkeys()
        if os.name != 'nt':
            from platform_runtime import PortableHotkeys
            return PortableHotkeys()
        return super().__new__(cls)

    def __init__(self):
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.labels = {}
        self.error = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        self.ready.wait(2)

    def run(self):
        import ctypes as C
        from ctypes import wintypes as W
        held = []
        user = C.WinDLL('user32', use_last_error=True)
        user.RegisterHotKey.argtypes = [W.HWND, C.c_int, W.UINT, W.UINT]
        user.UnregisterHotKey.argtypes = [W.HWND, C.c_int]
        user.PeekMessageW.argtypes = [C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT, W.UINT]
        try:
            held, self.labels = register_available(
                lambda ident, modifiers, key: user.RegisterHotKey(None, ident, modifiers, key),
                lambda ident: user.UnregisterHotKey(None, ident), altgr_types_text)
            if not held:
                self.error = 'Atajos de tiamos ocupados; utiliza el menú de los avatares.'
            self.ready.set()
            message = W.MSG()
            while not self.stop.wait(.03):
                while user.PeekMessageW(C.byref(message), None, 0x312, 0x312, 1):
                    index = int(message.wParam) - 0x7a10
                    if 0 <= index < len(KEYS):
                        self.events.put(KEYS[index][0])
        except Exception as error:
            self.error = f'No se pudieron registrar los atajos: {error}'
            self.ready.set()
        finally:
            for ident in held:
                user.UnregisterHotKey(None, ident)

    def close(self):
        self.stop.set()
        self.thread.join(timeout=2)


def monitor_work_area(position=None):
    if sys.platform == 'linux':
        from linux_desktop import work_area
        area = work_area(position)
        if area:
            return area
    if os.name != 'nt':
        import tkinter as tk
        root = tk._default_root
        if root is None:
            raise RuntimeError('Desktop display is not initialized.')
        return (root.winfo_vrootx(), root.winfo_vrooty(),
                root.winfo_vrootx() + root.winfo_vrootwidth(), root.winfo_vrooty() + root.winfo_vrootheight())
    user = C.WinDLL('user32')
    user.MonitorFromPoint.argtypes = [W.POINT, W.DWORD]
    user.MonitorFromPoint.restype = W.HANDLE
    user.GetMonitorInfoW.argtypes = [W.HANDLE, C.POINTER(_MonitorInfo)]
    point = W.POINT()
    if position is None:
        user.GetCursorPos(C.byref(point))
    else:
        point.x, point.y = map(int, position)
    info = _MonitorInfo()
    info.size = C.sizeof(info)
    if not user.GetMonitorInfoW(user.MonitorFromPoint(point, 2), C.byref(info)):
        raise OSError('No se pudo consultar el area de trabajo del monitor.')
    return info.work.left, info.work.top, info.work.right, info.work.bottom


def monitor_areas():
    """Work areas of every monitor, ordered left to right, then top to bottom."""
    areas = []
    if sys.platform == 'linux':
        from linux_desktop import bridge
        areas = [tuple(area) for area in bridge().refresh().get('monitors') or []]
    elif os.name == 'nt':
        user = C.WinDLL('user32')
        callback = C.WINFUNCTYPE(W.BOOL, W.HANDLE, W.HDC, C.POINTER(W.RECT), W.LPARAM)
        user.EnumDisplayMonitors.argtypes = [W.HDC, C.POINTER(W.RECT), callback, W.LPARAM]
        user.GetMonitorInfoW.argtypes = [W.HANDLE, C.POINTER(_MonitorInfo)]

        def collect(handle, _dc, _rect, _data):
            info = _MonitorInfo()
            info.size = C.sizeof(info)
            if user.GetMonitorInfoW(handle, C.byref(info)):
                areas.append((info.work.left, info.work.top, info.work.right, info.work.bottom))
            return True
        user.EnumDisplayMonitors(None, None, callback(collect), 0)
    if not areas:
        areas = [tuple(monitor_work_area())]
    return sorted(set(areas), key=lambda area: (area[0], area[1]))


def monitor_index(areas, point):
    """Index of the monitor containing, or nearest to, a point."""
    x, y = point
    return min(range(len(areas)), key=lambda index: max(areas[index][0] - x, 0, x - areas[index][2]) ** 2
               + max(areas[index][1] - y, 0, y - areas[index][3]) ** 2) if areas else 0
