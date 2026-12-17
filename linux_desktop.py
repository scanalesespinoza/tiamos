"""Optional GNOME integration for both Wayland and X11.

The compositor extension exposes terminal metadata only. Missing dependencies or
an unavailable extension leave the portable desktop working, without invented
focus, geometry or shortcuts. No subprocess is spawned by the UI polling loop.
"""
import json
import os
import queue
import time
import threading

from platform_runtime import PortableWindows

SERVICE = 'org.agentlings.Desktop'
OBJECT = '/org/agentlings/Desktop'
INTERFACE = 'org.agentlings.Desktop1'
# Actions grabbed by extension v2, which predates the visibility and
# observatory shortcuts and does not report its action list.
PLACEMENT_ACTIONS = ('cycle_next', 'cycle_previous')
EVENTS = ('top', 'left', 'right', 'toggle_visibility', 'observatory', 'cycle_next', 'cycle_previous')


class DesktopBridge:
    def __init__(self):
        self.data = {}
        self.error = None
        self.available = False
        self.events = queue.Queue()
        self.labels = {}
        self.actions = None
        self.attached = False
        self.want_shortcuts = False
        self.next_poll = 0
        self.next_attach = 0
        self.signature = None
        self.changed_at = 0
        self.legacy_v1 = False
        self.attach_failures = 0
        self.partial_since = None
        self.connection = None

    def call(self, method, signature=None, args=()):
        from gi.repository import Gio, GLib
        if self.connection is None:
            # A private connection makes shortcut ownership and cleanup per monitor.
            address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
            self.connection = Gio.DBusConnection.new_for_address_sync(address,
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                None, None)
        result = self.connection.call_sync(SERVICE, OBJECT, INTERFACE, method,
            GLib.Variant(signature, args) if signature else None, None,
            Gio.DBusCallFlags.NO_AUTO_START, 250, None)
        return result.unpack()

    def refresh(self, force=False):
        if not force and time.monotonic() < self.next_poll:
            return self.data
        try:
            data = json.loads(self.call('Snapshot')[0])
            # Poll fast only while focus, windows or the pointer move; an idle
            # desktop needs a few snapshots per second, not ten.
            signature = (data.get('foreground'), data.get('pointer'),
                         tuple((w.get('id'), tuple(w.get('client') or ()), w.get('minimized'))
                               for w in data.get('windows', [])))
            stamp = time.monotonic()
            if signature != self.signature:
                self.signature, self.changed_at = signature, stamp
            self.next_poll = stamp + (.1 if stamp - self.changed_at < 2 or data.get('events') else .35)
            if data.get('version') != 1:
                raise ValueError('Unsupported desktop protocol')
            now = time.monotonic()
            missing = set(self.actions or PLACEMENT_ACTIONS) - set(self.labels)
            if self.want_shortcuts and (not self.attached or
                    (missing and now >= self.next_attach)):
                # A failed grab can be transient during login or stale-binding
                # cleanup. Keep ownership, but retry without busy polling or
                # re-grabbing shortcuts that already work.
                attached = json.loads(self.call('Attach')[0])
                if 'top' in attached['labels'] and self.legacy_v1 is not None:
                    # A v1 extension answered a retry: never hold its arrow
                    # keys. The hotkey owner switches to named shortcuts.
                    self.call('Detach')
                    self.legacy_v1, self.want_shortcuts = True, False
                    attached = dict(attached, labels={})
                self.labels = attached['labels']
                self.actions = attached.get('actions')
                self.attached = bool(self.labels) or not self.legacy_v1
                data.update(attached)
                self._schedule_attach(now)
            elif self.attached:
                self.labels = data.get('labels', {})
            for event in data.get('events', []):
                if event in EVENTS:
                    self.events.put(event)
            self.data, self.available, self.error = data, True, data.get('error')
        except Exception:
            # A compositor restart invalidates all window IDs and shortcut claims.
            self.data, self.available, self.attached, self.labels = {}, False, False, {}
            self.attach_failures, self.partial_since = 0, None
            self.error = 'Integración GNOME no disponible; instala y activa la extensión de tiamos.'
            self.next_poll = time.monotonic() + 3
        return self.data

    def _schedule_attach(self, now):
        """Retry missing shortcuts without re-grabbing working ones forever.

        Every Attach releases and grabs all groups again, and GNOME Shell keeps
        an entry per grab. With nothing held (a login or cleanup race), retries
        back off from 3 s to a minute. With some groups held, a key that stays
        occupied for two minutes is left to the menus.
        """
        missing = set(self.actions or PLACEMENT_ACTIONS) - set(self.labels)
        if not missing:
            self.attach_failures, self.partial_since = 0, None
            self.next_attach = float('inf')
        elif self.labels:
            self.partial_since = self.partial_since if self.partial_since is not None else now
            self.next_attach = now + 3 if now - self.partial_since < 120 else float('inf')
        else:
            self.partial_since = None
            self.next_attach = now + min(60, 3 * 2 ** self.attach_failures)
            self.attach_failures += 1

    def close(self):
        if self.attached:
            try:
                self.call('Detach')
            except Exception:
                pass
        if self.connection:
            self.connection.close_sync(None)
        self.connection = None
        self.available = self.attached = self.want_shortcuts = False
        self.labels = {}
        self.actions = None


_bridges = threading.local()


def bridge():
    if not hasattr(_bridges, 'value'):
        _bridges.value = DesktopBridge()
    return _bridges.value


def work_area(position=None):
    data = bridge().refresh()
    point = position or data.get('pointer')
    areas = data.get('monitors', [])
    if point and areas:
        x, y = point
        return tuple(min(areas, key=lambda r: max(r[0]-x, 0, x-r[2])**2 + max(r[1]-y, 0, y-r[3])**2))
    return None


class LinuxWindows(PortableWindows):
    def foreground(self):
        return bridge().refresh().get('foreground')

    def inspect(self, ident):
        if not ident:
            return None
        from window_focus import Window
        for record in bridge().refresh().get('windows', []):
            if record['id'] == ident and record['pid'] != os.getpid():
                return Window(record['id'], record['pid'], record['app'], record['title'],
                    tuple(record['client']), record['visible'], record['minimized'])
        return None

    def all_terminal_windows(self):
        return [window for row in bridge().refresh().get('windows', [])
                if (window := self.inspect(row['id'])) is not None]

    def terminal_windows(self, token):
        return [window for window in self.all_terminal_windows() if f'Codex CLI [{token}]' in window.title]

    def activate(self, window):
        bridge().refresh(force=True)
        current = self.inspect(window.hwnd)
        if not current or (current.pid, current.executable) != (window.pid, window.executable):
            return False
        try:
            return bool(bridge().call('Activate', '(uu)', (window.hwnd, window.pid))[0])
        except Exception:
            return False


class LinuxHotkeys:
    def __init__(self):
        self.legacy = None
        self.compatibility_error = None
        self.bridge = bridge()
        self.events = self.bridge.events
        # Synthetic monitors must never reserve the real user's shortcuts.
        from platform_runtime import discovery_enabled
        self.bridge.want_shortcuts = discovery_enabled()
        if self.bridge.want_shortcuts:
            try:
                from linux_legacy_shortcuts import clear_owned
                clear_owned()
            except Exception:
                pass
        self.bridge.refresh(force=True)
        if self.bridge.attached and 'top' in self.bridge.labels:
            # Release v1 arrow grabs before adding the requested Page keys.
            self.bridge.call('Detach')
            self.bridge.want_shortcuts = self.bridge.attached = False
            self.bridge.labels = {}
            self._start_legacy()
        elif self.bridge.attached and self.bridge.actions is None:
            # Extension v2 grabs only the placement keys until the next login.
            # Deliver the newer actions through named custom shortcuts meanwhile.
            from linux_legacy_shortcuts import ACTIONS
            self._start_legacy({action: key for action, key in ACTIONS.items() if action not in PLACEMENT_ACTIONS})

    def _start_legacy(self, actions=None):
        try:
            from linux_legacy_shortcuts import LegacyShortcuts
            self.legacy = LegacyShortcuts(self.bridge.connection, self.events, actions)
        except Exception as error:
            self.compatibility_error = str(error)

    @property
    def labels(self):
        if not self.legacy:
            return self.bridge.labels
        return {**self.bridge.labels, **self.legacy.labels} if self.bridge.attached else self.legacy.labels

    @property
    def error(self):
        return self.compatibility_error or (self.legacy.error if self.legacy else None) or self.bridge.error

    def poll(self):
        if self.bridge.legacy_v1 is True:
            # v1 needs every action through named shortcuts, including the
            # placement pair a v2-style subset would have left out.
            self.bridge.legacy_v1 = None
            if self.legacy:
                self.legacy.close()
                self.legacy = None
            self._start_legacy()
        if self.legacy:
            self.legacy.poll()
        self.bridge.refresh()

    def close(self):
        if self.legacy:
            self.legacy.close()
        self.bridge.close()
