"""Small draggable Windows companions for today's local Codex conversations."""
from __future__ import annotations
import argparse
from contextlib import closing
import datetime as dt
import json
import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import threading
import time
from window_focus import Windows, WindowSnapshot, FULL_SIZE, HALF_SIZE, avatar_size, dock_position, foreground_selection
from cli_sessions import registrations, create_session, launch, thread_info
from avatar_layout import PLACEMENTS, cycle_position, arrange, GlobalHotkeys, monitor_work_area, place_companion
from session_activity import Activity, safe_preview
from session_status import status_code
from avatar_theme import DEFAULTS, ThemeSettings, palettes, read_config, write_config
from platform_runtime import VERSION, state_directory, lock_file, app_command, background_options, capabilities, open_text, discovery_enabled

BASE = Path(__file__).resolve().parent
STATE = state_directory()
CODEX = Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    temp.replace(path)


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def running():
    status = load_json(STATE / 'status.json', {})
    return status if time.time() - status.get('heartbeat', 0) < 8 else None


from session_trace import Trace
from loop_guard import QUIT, StepGuard

CLIENT_SCAN_SECONDS = 10
STATUS_HEARTBEAT_SECONDS = 3  # well inside running()'s 8 s window, even under load


class Reader:
    def __init__(self, codex=CODEX, cli_only=False, registration_loader=registrations, discover=False, included_loader=None):
        self.codex = codex
        self.traces = {}
        self.cli_only = cli_only
        self.registration_loader = registration_loader
        self.discovery = None
        self.claude = None
        self.elevated = None
        if sys.platform == 'linux' and cli_only and discover and os.environ.get('TIAMOS_DISABLE_ELEVATED_OBSERVER', os.environ.get('AGENTLINGS_DISABLE_ELEVATED_OBSERVER')) != '1':
            from elevated_sessions import ElevatedSessions
            self.elevated = ElevatedSessions()
        self.included_loader = included_loader or (lambda: {})
        self.clients, self.clients_at = None, 0.0
        if discover:
            from terminal_discovery import TerminalDiscovery
            from claude_sessions import ClaudeSessions
            if os.name == 'nt':
                self.discovery = TerminalDiscovery()
                self.claude = ClaudeSessions()
            else:
                from portable_discovery import PortableDiscovery, PortableClaudeSessions
                self.discovery = PortableDiscovery()
                self.claude = PortableClaudeSessions()

    def close(self):
        if self.discovery:
            self.discovery.close()

    def snapshot(self, now=None):
        now = now or dt.datetime.now().astimezone()
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        included = self.included_loader()
        terminals = self.registration_loader() if self.cli_only else {}
        terminals = {ident: record for ident, record in terminals.items() if record.get('started_at', 0) >= midnight}
        db = self.codex / 'state_5.sqlite'
        if not db.exists() and self.claude is None:
            raise RuntimeError('No se encuentra la base local de chats de Codex.')
        rows = []
        if db.exists():
            with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=2)) as connection:
                extra = ' OR id IN (' + ','.join('?' for _ in terminals) + ')' if terminals else ''
                columns = {row[1] for row in connection.execute('PRAGMA table_info(threads)')}
                title = "COALESCE(NULLIF(name,''),title)" if 'name' in columns else 'title'
                cwd = 'cwd' if 'cwd' in columns else "''"
                name = 'name' if 'name' in columns else "''"
                fields = f'id, {title}, rollout_path, source, {cwd}, {name}, title, updated_at'
                if self.discovery:
                    rows = connection.execute(f'''SELECT {fields} FROM threads WHERE archived=0
                        AND attached_thread_parent_id IS NULL ORDER BY updated_at DESC LIMIT 500''').fetchall()
                else:
                    rows = connection.execute(f'''SELECT {fields}
                        FROM threads WHERE archived=0 AND (updated_at>=?{extra})
                        AND attached_thread_parent_id IS NULL ORDER BY updated_at DESC''', (midnight, *terminals)).fetchall()
                missing = [ident for ident, record in included.items() if record.get('provider') == 'codex'
                           and ident not in {row[0] for row in rows}]
                if missing:
                    placeholders = ','.join('?' for _ in missing)
                    rows.extend(connection.execute(f'''SELECT {fields} FROM threads WHERE archived=0
                        AND attached_thread_parent_id IS NULL AND id IN ({placeholders})''', missing).fetchall())
        if self.discovery:
            from terminal_discovery import native_clients
            # Process discovery at most every 10 s; transcripts are still read every cycle.
            if self.clients is None or time.monotonic() - self.clients_at >= CLIENT_SCAN_SECONDS:
                self.clients, self.clients_at = native_clients(), time.monotonic()
            clients = self.clients
            metadata = [{'id': row[0], 'cwd': row[4], 'name': row[5], 'title': row[6], 'recent': row[7] >= midnight} for row in rows]
            metadata.extend(self.claude.metadata(clients, now, included))
            terminals.update(self.discovery.update(metadata, clients=clients))
        result = []
        seen = set()
        for ident, title, path, source, cwd, name, original_title, updated_at in rows:
            if 'subagent' in source.lower():
                continue
            if self.cli_only and source not in ('cli', '"cli"') and ident not in terminals and ident not in included:
                continue
            if updated_at < midnight and ident not in terminals and ident not in included:
                continue
            seen.add(ident)
            if ident not in self.traces or self.traces[ident].path != Path(path):
                self.traces[ident] = Trace(path)
            trace = self.traces[ident]
            try:
                trace.read()
            except FileNotFoundError:
                continue
            # Actual turn activity, rather than a rename or metadata update.
            terminal = terminals.get(ident)
            if not terminal and ident not in included and (trace.last_activity is None or trace.last_activity.date() != now.date()):
                continue
            state = 'working' if trace.active else 'sleeping'
            if terminal and not terminal.get('live'):
                state = 'sleeping'
            chat = {'id': ident, 'title': title or 'Chat de Codex', 'state': state}
            if ident in included:
                chat['title'] = safe_preview(chat['title'], 100)
            if self.cli_only:
                if ident in included and not terminal:
                    chat['state'] = 'sleeping'
                    terminal = {'kind': 'unbound', 'live': False}
                chat['provider'] = 'codex'
                chat['terminal'] = terminal
                chat['project'] = safe_preview(str(cwd).replace('\\', '/').rstrip('/').rsplit('/', 1)[-1], 60)
                chat['cwd'] = str(cwd or '')
                chat['activity'] = trace.activity.summary()
            result.append(chat)
        self.traces = {key: trace for key, trace in self.traces.items() if key in seen}
        if self.claude:
            result.extend(self.claude.snapshot(terminals))
        if self.elevated:
            result.extend(self.elevated.snapshot())
        return result


def serve():
    from avatar_starred import StarredMarker, StarredMenu, preferences, footprint, avatar_origin, occupied_rect
    import tkinter as tk
    from session_details import DetailsCard, compact_caption
    from avatar_personality import ACCESSORIES, COLORS, COLOR_NAMES, Notices, customize, identity, render_frames, visual_state
    from agent_sounds import Sounds, SoundEvents, SoundMenu
    from session_attention import AttentionInbox
    from attention_inbox import AttentionWindow
    from avatar_paint import AvatarPaint
    from PIL import Image, ImageTk
    import ctypes
    # Keep Tk window coordinates aligned with physical pixels on scaled displays.
    if os.name == 'nt':
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    STATE.mkdir(parents=True, exist_ok=True)
    lock = lock_file(STATE / 'instance.lock')
    if lock is None:
        return
    root = tk.Tk()
    root.withdraw()
    root.title('tiamos')
    identities = load_json(STATE / 'identities.json', {})
    notices = Notices(load_json(STATE / 'notices.json', {}))
    attention = AttentionInbox(load_json(STATE / 'attention.json', {}))
    quiet = tk.BooleanVar(value=load_json(STATE / 'preferences.json', {}).get('quiet', False))
    sounds = Sounds(STATE)
    sound_events = SoundEvents()
    from avatar_order import DIVIDER, GroupDivider, Spotlight, ago_text, finished_at, groups as activity_groups
    spotlight = Spotlight()
    event_times = {}
    group_order = ([], [])

    def save_quiet():
        atomic_json(STATE / 'preferences.json', {'quiet': quiet.get()})
        if quiet.get():
            sounds.stop()

    def acknowledge(ident):
        # Hover details, opening the terminal and the inbox all count as attention.
        spotlight.attend(ident, event_times)
        if notices.acknowledge(ident):
            atomic_json(STATE / 'notices.json', notices.records)

    def animation(entry, state):
        if state not in entry['animations']:
            images = render_frames(state, entry['accent'], entry['accessory'], entry['theme']['background'])
            entry['animations'][state] = (
                [ImageTk.PhotoImage(frame) for frame in images],
                [ImageTk.PhotoImage(frame.resize((80, 52), Image.Resampling.LANCZOS)) for frame in images])
        return entry['animations'][state]
    positions_path = STATE / 'positions.json'
    positions = load_json(positions_path, {})
    widgets = {}
    themes = ThemeSettings(STATE / 'themes.json')

    def refresh_themes(force=False):
        if themes.reload(force):
            for entry in widgets.values():
                theme = themes.get(entry['chat'].get('provider'))
                entry['theme'] = theme
                for surface in ('window', 'title', 'picture', 'label', 'badge'):
                    entry['paint'].configure(surface, bg=theme['background'])
                entry['paint'].configure('title', fg=theme['foreground'])
                entry['paint'].configure('label', fg=theme['foreground'])
                entry['paint'].configure('badge', fg=theme['notice'])
                # Drop the shown image before freeing it: Tk re-resolves a label's
                # image on every configure, and a hidden avatar is not repainted.
                entry['paint'].configure('picture', image='')
                entry['animations'].clear()
                entry['frame'] = 0

    updates = queue.Queue(maxsize=1)
    stop = threading.Event()
    shown_history = load_json(STATE / 'shown-history.json', {})
    hidden_ids = set(load_json(STATE / 'visibility.json', {}).get('hidden', []))
    starred = preferences(load_json(STATE / 'starred.json', {}))

    def is_starred(ident):
        return starred.get(ident, {}).get('enabled', False)
    reader = Reader(cli_only=True, discover=discovery_enabled(),
                    included_loader=shown_history.copy)
    last_error = None
    native = Windows()
    bindings_path = STATE / 'window-bindings.json'
    bindings = load_json(bindings_path, {})
    selected = None
    pending = None
    bind_request = None
    focus_error = None
    selection_epoch = 0
    layout_path = STATE / 'layout.json'
    layout = load_json(layout_path, {'mode': 'top', 'manual': [], 'order': []})
    if layout.get('mode') not in dict(PLACEMENTS):
        layout['mode'] = 'top'
    manual_ids = set(layout.get('manual', []))
    layout_order = list(layout.get('order', []))
    layout_area = monitor_work_area()
    follow_selection = False
    avatars_hidden = False
    hotkeys = GlobalHotkeys()

    def toggle_visibility():
        nonlocal avatars_hidden
        avatars_hidden = not avatars_hidden
        details.hide()
        for entry in widgets.values():
            entry['drag'].clear()
            if avatars_hidden:
                entry['window'].withdraw()
                entry['starred_marker'].hide()
            elif entry['chat']['id'] not in hidden_ids and not observatory.visible():
                entry['window'].deiconify()

    def toggle_one(ident):
        details.hide()
        if ident in hidden_ids:
            hidden_ids.remove(ident)
        else:
            hidden_ids.add(ident)
        atomic_json(STATE / 'visibility.json', {'hidden': sorted(hidden_ids)})

    def show_all():
        details.hide()
        hidden_ids.difference_update(widgets)
        atomic_json(STATE / 'visibility.json', {'hidden': sorted(hidden_ids)})
        if avatars_hidden:
            toggle_visibility()

    def set_quiet(value):
        quiet.set(value)
        save_quiet()

    def save_layout():
        layout.update(manual=sorted(manual_ids), order=layout_order)
        atomic_json(layout_path, layout)

    def apply_layout(anchor):
        nonlocal layout_area, follow_selection
        details.hide()
        if anchor in ('cycle_next', 'cycle_previous'):
            anchor = cycle_position(layout['mode'], 1 if anchor == 'cycle_next' else -1)
        layout['mode'] = anchor
        layout_area = monitor_work_area()
        follow_selection = False
        manual_ids.difference_update(widgets)
        for entry in widgets.values():
            entry['manual'] = False
            entry['docked'] = False
        save_layout()
        position_group(force=True)

    def position_group(force=False):
        from group_menu import MENU_ID, MENU_SIZE
        if observatory.visible():
            # The observatory draws every companion; floating ones stay out of its way.
            if group_menu.window.state() != 'withdrawn':
                group_menu.window.withdraw()
            divider.hide()
            return
        if avatars_hidden and not force:
            divider.hide()
            return

        def automatic(ident):
            return (ident in widgets and ident not in hidden_ids and not widgets[ident]['manual']
                    and not widgets[ident]['docked'])
        # Active companions first, then inactive ones, each newest first.
        active = [ident for ident in group_order[0] if automatic(ident)]
        inactive = [ident for ident in group_order[1] if automatic(ident)]
        known = set(group_order[0]) | set(group_order[1])
        inactive += [ident for ident in layout_order if automatic(ident) and ident not in known]
        items = [(ident, *footprint(widgets[ident]['size'], layout['mode'], is_starred(ident))) for ident in active]
        if active and inactive:
            horizontal = layout['mode'] in ('top', 'bottom')
            items.append((DIVIDER, 12, HALF_SIZE[1]) if horizontal else (DIVIDER, HALF_SIZE[0], 12))
        items += [(ident, *footprint(widgets[ident]['size'], layout['mode'], is_starred(ident))) for ident in inactive]
        if not (active and inactive) or avatars_hidden:
            divider.hide()
        if not items:
            rectangles = [occupied_rect((widgets[ident]['window'].winfo_x(), widgets[ident]['window'].winfo_y(), *widgets[ident]['size']),
                                        layout['mode'], is_starred(ident))
                          for ident in layout_order if ident in widgets and ident not in hidden_ids]
            if rectangles:
                from avatar_layout import menu_after
                x, y, width, height = rectangles[-1]
                area = monitor_work_area((x + width // 2, y + height // 2))
                group_menu.place(*menu_after(rectangles, area, layout['mode']))
                return
        items.append((MENU_ID, MENU_SIZE, MENU_SIZE))
        for ident, (x, y) in arrange(items, layout_area, layout['mode']).items():
            if ident == MENU_ID:
                group_menu.place(x, y)
                continue
            if ident == DIVIDER:
                if not avatars_hidden:
                    horizontal = layout['mode'] in ('top', 'bottom')
                    divider.place(x, y, *((12, HALF_SIZE[1]) if horizontal else (HALF_SIZE[0], 12)))
                continue
            entry = widgets[ident]
            x, y = avatar_origin(x, y, entry['size'], layout['mode'], is_starred(ident))
            if entry['position'] != (x, y):
                place_companion(entry, x, y)
            positions[ident] = [x, y]

    marker_geometry = ()

    def sync_markers():
        nonlocal marker_geometry
        floating = not avatars_hidden and not observatory.visible()
        geometry = tuple((ident, str(entry['window']), entry['position'], entry['size'],
                          floating and ident not in hidden_ids)
                         for ident, entry in widgets.items() if is_starred(ident))
        if geometry != marker_geometry:
            # Commit pending moves once when marked companions change geometry.
            # Read the actual result: desktop managers can constrain a requested
            # position (for example, below the macOS menu bar).
            root.update_idletasks()
            marker_geometry = geometry
        for ident, entry in widgets.items():
            if not is_starred(ident):
                entry['starred_marker'].destroy()
                continue
            window = entry['window']
            entry['starred_marker'].sync(
                (window.winfo_x(), window.winfo_y(), *entry['size']), layout['mode'],
                starred.get(ident, {}).get('symbol', 'star'),
                visible=floating and ident not in hidden_ids,
                background=entry['theme']['background'])

    def bound_window(ident, inspect=None):
        binding = bindings.get(ident)
        if binding:
            terminal = widgets.get(ident, {}).get('terminal') or {}
            if not binding.get('manual') and terminal.get('kind') == 'unbound':
                return None
            window = (inspect or native.inspect)(binding['hwnd'])
            if window and window.pid == binding['pid'] and window.executable == binding['executable']:
                return window
        return None

    def associate(ident, window, manual=False, tab_id=None):
        nonlocal selected, focus_error, selection_epoch, follow_selection
        bindings[ident] = {'hwnd': window.hwnd, 'pid': window.pid, 'executable': window.executable, 'manual': manual}
        if sys.platform == 'linux' and manual:
            from linux_tabs import selected_tab
            bindings[ident]['tab_id'] = tab_id or selected_tab(window)
        atomic_json(bindings_path, bindings)
        selected = ident
        selection_epoch = time.time()
        focus_error = None
        widgets[ident]['docked'] = True
        widgets[ident]['greet_until'] = time.monotonic() + 1.2
        acknowledge(ident)
        follow_selection = True

    def open_chat(ident):
        nonlocal pending, selected, focus_error
        details.hide()
        entry = widgets[ident]
        entry['drag'].clear()
        target = bound_window(ident)
        terminal = entry.get('terminal') or {}
        if target and (bindings.get(ident, {}).get('manual') or terminal.get('live')):
            if not native.activate(target):
                focus_error = 'El escritorio no permitió activar la terminal. Selecciónala y vuelve a intentar.'
                return 'break'
            manual_tab = bindings.get(ident, {}).get('tab_id')
            if terminal.get('kind') == 'tab' or manual_tab:
                from terminal_discovery import select_tab
                try:
                    select_tab(dict(terminal, hwnd=target.hwnd, window_pid=target.pid, tab_id=manual_tab) if manual_tab else terminal)
                except RuntimeError as error:
                    focus_error = str(error)
                    return 'break'
            associate(ident, target, manual=bindings.get(ident, {}).get('manual', False), tab_id=manual_tab)
            return 'break'
        try:
            if terminal.get('elevated'):
                raise RuntimeError('Este agente sigue abierto con permisos elevados. Selecciona su pestaña en la terminal; tiamos no abre otra sesión administrativa.')
            if entry['chat'].get('provider') == 'claude':
                from claude_sessions import launch_claude
                launch_claude(entry['chat'])
            else:
                launch(ident)
            reader.clients = None  # our own launch: rescan processes now, not in up to 10 s
            pending = (ident, time.monotonic() + 20)
            focus_error = None
        except (OSError, RuntimeError, ValueError) as error:
            focus_error = str(error)
            if os.name != 'nt':
                from tkinter import messagebox
                messagebox.showinfo('tiamos', focus_error, parent=root)
        return 'break'

    def bind_to_next_window(ident):
        nonlocal bind_request, focus_error
        bind_request = (ident, time.monotonic() + 8)
        focus_error = None

    details = DetailsCard(root, widgets, open_chat, on_view=acknowledge)

    def attention_rows():
        return attention.rows(widgets, notices.records, time.time(), available=not last_error)

    def acknowledge_attention(row):
        if row['kind'] == 'result':
            record = notices.records.get(row['id']) or {}
            if record.get('completed_at') == row['at']:
                acknowledge(row['id'])
        elif attention.acknowledge(row['id'], row['kind'], row['at']):
            atomic_json(STATE / 'attention.json', attention.snapshot())

    inbox = AttentionWindow(root, attention_rows, open_chat, acknowledge_attention, details.hide)
    # Hover cards would cover the inbox while the pointer crosses avatars.
    details.blocked = inbox.visible

    def observatory_visibility(visible):
        details.hide()
        for entry in widgets.values():
            entry['drag'].clear()
        if visible:
            for entry in widgets.values():
                entry['paint'].visible(False)
                entry['starred_marker'].hide()
            group_menu.window.withdraw()
            divider.hide()
        else:
            position_group(force=True)

    def open_from_observatory(ident):
        if ident in widgets:
            open_chat(ident)

    def acknowledge_session(ident):
        for row in attention_rows():
            if row['id'] == ident:
                acknowledge_attention(row)
        observatory.dirty = True

    from observatory import ObservatoryWindow
    observatory_failures = [0]
    # Optional, read-only context-peer network: a helper process in tiamos's own
    # virtual environment; nothing starts unless an observer identity is installed.
    from peer_network import PeerNetwork
    peers = PeerNetwork()
    peers.start()
    observatory = ObservatoryWindow(root, widgets, pending=notices.pending, open_session=open_from_observatory,
                                    acknowledge_session=acknowledge_session, on_visibility=observatory_visibility,
                                    hotkeys=lambda: hotkeys.labels, available=lambda: not last_error,
                                    settings=load_json(STATE / 'observatory.json', {}),
                                    save_settings=lambda data: atomic_json(STATE / 'observatory.json', data),
                                    input_since=lambda: attention.input_since, spotlight=lambda: spotlight.current,
                                    attend=acknowledge, peers=peers)

    def show_historical(record):
        from session_history import history_pin
        shown_history[record['id']] = history_pin(record)
        atomic_json(STATE / 'shown-history.json', shown_history)
        hidden_ids.discard(record['id'])
        atomic_json(STATE / 'visibility.json', {'hidden': sorted(hidden_ids)})
        if avatars_hidden:
            toggle_visibility()

    def today_only():
        shown_history.clear()
        atomic_json(STATE / 'shown-history.json', shown_history)

    def history_loader():
        from session_history import load_history
        known = load_json(STATE / 'claude-sessions.json', {})
        pins = load_json(STATE / 'shown-history.json', {})
        roots = {record['config_dir'] for record in [*known.values(), *pins.values()] if record.get('config_dir')}
        return load_history(CODEX, roots)

    divider = GroupDivider(root)
    from group_menu import GroupMenu, HistoryPicker
    history_picker = HistoryPicker(root, history_loader, show_historical, lambda: set(widgets))
    group_menu = GroupMenu(root, details, widgets, lambda: avatars_hidden, lambda: hidden_ids,
                           toggle_visibility, toggle_one, history_picker.show, today_only, sounds, quiet.get,
                           show_all=show_all, set_quiet=set_quiet, place_group=apply_layout,
                           shutdown=lambda: quit_all(), hotkeys=lambda: hotkeys.labels,
                           show_attention=inbox.show, attention_count=lambda: attention.count(widgets, notices.records),
                           show_observatory=observatory.toggle)
    position_group()

    def worker():
        try:
            while not stop.is_set():
                try:
                    update = (reader.snapshot(), None)
                except Exception as error:
                    update = (None, f'{type(error).__name__}: {error}')
                try:
                    updates.get_nowait()
                except queue.Empty:
                    pass
                updates.put(update)
                stop.wait(2)
        finally:
            reader.close()

    def bounds():
        if os.name != 'nt':
            left, top, right, bottom = monitor_work_area()
            return left, top, right - left, bottom - top
        user32 = ctypes.windll.user32
        return tuple(user32.GetSystemMetrics(index) for index in (76, 77, 78, 79))

    def clamp(x, y, size=FULL_SIZE, ident=None):
        left, top, width, height = bounds()
        x, y, outer_width, outer_height = occupied_rect((x, y, *size), layout['mode'], is_starred(ident))
        x, y = max(left, min(x, left + width - outer_width)), max(top, min(y, top + height - outer_height))
        return avatar_origin(x, y, size, layout['mode'], is_starred(ident))

    def save_position(ident, window):
        if ident in widgets and widgets[ident]['docked']:
            return
        positions[ident] = [window.winfo_x(), window.winfo_y()]
        atomic_json(positions_path, positions)

    def quit_all():
        stop.set()
        try:
            hotkeys.close()
            peers.close()
            for ident, entry in widgets.items():
                save_position(ident, entry['window'])
            atomic_json(STATE / 'status.json', {'heartbeat': 0, 'running': False})
        finally:
            root.destroy()  # quitting never leaves a running app without its worker

    def make_widget(chat):
        ident = chat['id']
        known_identity = ident in identities
        accent, accessory = identity(ident, identities)
        theme = themes.get(chat.get('provider'))
        if not known_identity:
            atomic_json(STATE / 'identities.json', identities)
        window = tk.Toplevel(root)
        window.withdraw()
        window.title('tiamos - ' + chat['title'])
        window.overrideredirect(True)
        window.attributes('-topmost', True)
        window.configure(bg=theme['background'], highlightbackground='#46536b', highlightthickness=1)
        window.attributes('-alpha', 1)
        width, height = HALF_SIZE
        location = positions.get(ident, [layout_area[0] + 12, layout_area[1] + 12])
        x, y = clamp(int(location[0]), int(location[1]), HALF_SIZE, ident)
        positions.setdefault(ident, [x, y])
        window.geometry(f'{width}x{height}{x:+d}{y:+d}')
        title = tk.Label(window, text=chat['title'][:12], bg=theme['background'], fg=theme['foreground'], font=('Segoe UI', 6), anchor='center', pady=0, padx=0, borderwidth=0)
        title.pack(fill='x')
        picture = tk.Label(window, bg=theme['background'], borderwidth=0, padx=0, pady=0)
        picture.pack(fill='both', expand=True)
        label = tk.Label(window, bg=theme['background'], fg=theme['foreground'], font=('Segoe UI', 6), pady=0, padx=0, borderwidth=0)
        # Allocate the caption before the sprite, leaving a dedicated bottom
        # strip for XP. The compact sprite can yield space without clipping text.
        label.pack(side='bottom', before=title, pady=(0, 5))
        drag = {}
        entry = {'window': window, 'picture': picture, 'title': title, 'label': label, 'state': chat['state'], 'frame': 0, 'size': HALF_SIZE, 'docked': False, 'drag': drag, 'chat_title': chat['title'], 'manual': ident in manual_ids}
        entry.update(position=(x, y), accent=accent, accessory=accessory, theme=theme, animations={}, visual=None, celebrate_until=0, greet_until=0)
        badge = tk.Label(window, text='●', fg=theme['notice'], bg=theme['background'], font=('Segoe UI', 8), borderwidth=0, padx=0, pady=0)
        entry['badge'] = badge
        entry['paint'] = AvatarPaint(window=window, title=title, picture=picture, label=label, badge=badge)
        xp_bar = tk.Frame(window, bg=accent, height=2, borderwidth=0)
        entry['xp_bar'] = xp_bar
        entry['chat'] = chat
        widgets[ident] = entry
        if ident not in layout_order:
            layout_order.append(ident)
            save_layout()

        def press(event):
            details.hide()
            drag.update(x=event.x_root - window.winfo_x(), y=event.y_root - window.winfo_y())

        def move(event):
            if drag:
                entry['docked'] = False
                entry['manual'] = True
                manual_ids.add(ident)
                x, y = clamp(event.x_root - drag['x'], event.y_root - drag['y'], entry['size'], ident)
                place_companion(entry, x, y)

        def release(event):
            save_position(ident, window)
            if entry['manual']:
                save_layout()
            drag.clear()

        menu = tk.Menu(window, tearoff=False)
        menu.add_command(label='Ver detalles de la sesión', command=lambda: details.show(ident, pinned=True))
        menu.add_command(label='Perfil · nivel y estadísticas', command=lambda: details.show(ident, pinned=True, profile=True))
        menu.add_command(label='Abrir terminal y seleccionar', command=lambda: open_chat(ident))
        menu.add_command(label='Vincular: elige una ventana en 8 s', command=lambda: bind_to_next_window(ident),
                         state='normal' if os.name == 'nt' else 'disabled')
        menu.add_separator()
        def change_starred(record):
            starred[ident] = record
            atomic_json(STATE / 'starred.json', starred)
            x, y = clamp(*entry['position'], entry['size'], ident)
            place_companion(entry, x, y)
            position_group()
            sync_markers()

        starred_menu = StarredMenu(menu, starred.get(ident, {}), change_starred)
        menu.add_cascade(label='Starred', menu=starred_menu.menu)
        entry['starred_menu'] = starred_menu
        appearance_menu = tk.Menu(menu, tearoff=False)
        color_choice = tk.IntVar(value=COLORS.index(accent))
        accessory_choice = tk.IntVar(value=accessory)

        def change_appearance(reset=False):
            accent, accessory = customize(ident, identities, color_choice.get(), accessory_choice.get(), reset=reset)
            atomic_json(STATE / 'identities.json', identities)
            color_choice.set(COLORS.index(accent))
            accessory_choice.set(accessory)
            entry.update(accent=accent, accessory=accessory, frame=0)
            entry['xp_bar'].configure(bg=accent)
            entry['paint'].configure('title', fg=entry['theme']['foreground'])
            entry['animations'].clear()
            details.refresh()

        color_menu = tk.Menu(appearance_menu, tearoff=False)
        for index, name in enumerate(COLOR_NAMES):
            color_menu.add_radiobutton(label=name, variable=color_choice, value=index, command=change_appearance)
        appearance_menu.add_cascade(label='Color', menu=color_menu)
        accessory_menu = tk.Menu(appearance_menu, tearoff=False)
        for index, name in enumerate(ACCESSORIES):
            accessory_menu.add_radiobutton(label=name, variable=accessory_choice, value=index, command=change_appearance)
        appearance_menu.add_cascade(label='Accesorio', menu=accessory_menu)
        appearance_menu.add_separator()
        appearance_menu.add_command(label='Restablecer aspecto automático', command=lambda: change_appearance(reset=True))
        menu.add_cascade(label='Personalizar compañero', menu=appearance_menu)
        for anchor, placement_label in PLACEMENTS:
            menu.add_command(label=placement_label, accelerator=hotkeys.labels.get(anchor, ''), command=lambda mode=anchor: apply_layout(mode))
        for action, text in [('cycle_next', 'Siguiente ubicación'), ('cycle_previous', 'Ubicación anterior')]:
            if action in hotkeys.labels:
                menu.add_command(label=text, accelerator=hotkeys.labels[action], command=lambda mode=action: apply_layout(mode))
        menu.add_separator()
        menu.add_checkbutton(label='Modo tranquilo', variable=quiet, command=save_quiet)
        sound_menu = SoundMenu(menu, sounds, quiet.get)
        menu.add_cascade(label='Sonidos', menu=sound_menu.menu)
        menu.add_command(label='Editar colores globales', command=edit_themes)
        menu.add_command(label='Recargar colores', command=lambda: refresh_themes(force=True))
        menu.add_command(label='Observatorio de agentes', accelerator=hotkeys.labels.get('observatory', ''),
                         command=observatory.toggle)
        menu.add_command(label='Ocultar avatares', accelerator=hotkeys.labels.get('toggle_visibility', ''), command=toggle_visibility)
        menu.add_command(label='Apagar todos', command=quit_all)
        menu.add_command(label='Cerrar menu')

        def show_menu(event):
            sound_menu.refresh()
            return details.popup_menu(menu, event.x_root, event.y_root)

        entry['starred_marker'] = StarredMarker(root, show_menu, lambda: open_chat(ident))

        for surface in (window, title, picture, label, badge, xp_bar):
            surface.bind('<ButtonPress-1>', press)
            surface.bind('<B1-Motion>', move)
            surface.bind('<ButtonRelease-1>', release)
            surface.bind('<Double-Button-1>', lambda event: open_chat(ident))
            surface.bind('<Button-3>', show_menu)
            surface.bind('<Enter>', lambda event: details.request(ident))
            surface.bind('<Leave>', lambda event: details.leave())

    tick_number = 0
    last_status = [None, 0.0]

    tick_guard = StepGuard('tiamos tick')

    def tick():
        # The loop always reschedules itself: one failing step (a UI bug, a bad
        # file) must never freeze every avatar and the observatory.
        nonlocal tick_number
        if tick_guard.run(tick_step) is QUIT:
            return
        # Advanced even after a failure, so periodic work keyed on the counter
        # does not repeat every 100 ms.
        tick_number += 1
        root.after(100, tick)

    def tick_step():
        nonlocal last_error, tick_number, selected, pending, bind_request, focus_error, event_times, group_order
        if hasattr(hotkeys, 'poll'):
            hotkeys.poll()
        observed_windows = WindowSnapshot(native.inspect)
        history_picker.poll()
        if tick_number % 10 == 0:
            refresh_themes()
        if (STATE / 'stop').exists():
            (STATE / 'stop').unlink(missing_ok=True)
            quit_all()
            return QUIT
        while True:
            try:
                action = hotkeys.events.get_nowait()
                if action == 'toggle_visibility':
                    toggle_visibility()
                elif action == 'observatory':
                    observatory.toggle()
                else:
                    apply_layout(action)
            except queue.Empty:
                break
        try:
            chats, error = updates.get_nowait()
            if error != last_error:
                observatory.feed.system('Sin conexión con los lectores de sesiones' if error
                                        else 'Conexión con los lectores restablecida', 'error' if error else 'info')
            last_error = error
            if chats is not None:
                if attention.observe(chats, time.time()):
                    atomic_json(STATE / 'attention.json', attention.snapshot())
                sound_event = sound_events.observe(chats, time.time())
                if sound_event and not quiet.get() and not error:
                    sounds.play(sound_event)
                observatory.observe(chats, time.time())
                active_ids, inactive_ids, event_times = activity_groups(
                    {chat['id']: chat for chat in chats}, attention.input_since)
                group_order = (active_ids, inactive_ids)
                changed, celebrations = notices.observe(chats, time.time())
                if changed:
                    atomic_json(STATE / 'notices.json', notices.records)
                wanted = {chat['id'] for chat in chats}
                for ident in list(widgets):
                    if ident not in wanted:
                        save_position(ident, widgets[ident]['window'])
                        removed = widgets.pop(ident)
                        removed['starred_marker'].destroy()
                        removed['window'].destroy()
                        if selected == ident:
                            selected = None
                for chat in chats:
                    if chat['id'] not in widgets:
                        make_widget(chat)
                    entry = widgets[chat['id']]
                    if chat['id'] in celebrations:
                        entry['celebrate_until'] = time.monotonic() + 3
                    if entry['state'] != chat['state']:
                        entry['frame'] = 0
                    entry['state'] = chat['state']
                    entry['chat'] = chat
                    entry['observed_at'] = time.time()
                    entry['chat_title'] = chat['title']
                    entry['terminal'] = chat.get('terminal')
                    terminal = chat.get('terminal') or {}
                    host = observed_windows.inspect(terminal.get('hwnd')) if terminal.get('live') else None
                    if host and host.pid == terminal.get('window_pid') and (terminal.get('kind') == 'tab' or (terminal.get('token') and terminal['token'] in host.title)) and (sys.platform != 'linux' or not bindings.get(chat['id'], {}).get('manual')):
                        binding = {'hwnd': host.hwnd, 'pid': host.pid, 'executable': host.executable, 'manual': False}
                        if bindings.get(chat['id']) != binding:
                            bindings[chat['id']] = binding
                            atomic_json(bindings_path, bindings)
                    entry['window'].title('tiamos - ' + chat['title'])
        except queue.Empty:
            pass
        foreground = native.foreground()
        active_window = observed_windows.inspect(foreground)
        if bind_request:
            ident, deadline = bind_request
            if ident not in widgets or time.monotonic() > deadline:
                bind_request = None
                focus_error = 'Vinculacion cancelada'
            elif active_window and active_window.terminal and active_window.visible and not active_window.minimized:
                associate(ident, active_window, manual=True)
                bind_request = None
        if pending:
            ident, deadline = pending
            if ident not in widgets or time.monotonic() > deadline:
                pending = None
                focus_error = 'No se encontró la terminal de la sesión.'
            elif (widgets[ident].get('terminal') or {}).get('live') and bound_window(ident, observed_windows.inspect):
                target = bound_window(ident, observed_windows.inspect)
                if native.activate(target):
                    associate(ident, target)
                else:
                    focus_error = 'El escritorio no permitió activar la terminal. Selecciónala y vuelve a intentar.'
                pending = None
        valid_bindings = {}
        for ident, entry in widgets.items():
            host = bound_window(ident, observed_windows.inspect)
            if not host or not host.visible or host.minimized:
                continue
            terminal = entry.get('terminal') or {}
            tab_id = bindings.get(ident, {}).get('tab_id') or terminal.get('tab_id')
            if sys.platform == 'linux' and tab_id:
                from linux_tabs import tab_selected
                if tab_selected(host, tab_id):
                    valid_bindings[ident] = host.hwnd
            elif terminal.get('kind') == 'tab':
                # Do not highlight a CLI from an inactive tab of this window.
                fresh = terminal.get('heartbeat', 0) >= selection_epoch
                if (fresh and terminal.get('selected')) or (not fresh and ident == selected):
                    valid_bindings[ident] = host.hwnd
            elif terminal.get('live') or bindings.get(ident, {}).get('manual'):
                valid_bindings[ident] = host.hwnd
        next_selected = foreground_selection(valid_bindings, foreground, selected)
        if next_selected != selected:
            selected = next_selected
            if selected in widgets and follow_selection:
                widgets[selected]['docked'] = True
        if selected in widgets:
            spotlight.attend(selected, event_times)
        blinking = spotlight.update({ident: event_times.get(ident, 0.0) for ident in widgets})
        blink_on = (tick_number // 5) % 2 == 0
        observing = observatory.visible()
        for ident, entry in widgets.items():
            entry['unavailable'] = bool(last_error)
            host = bound_window(ident, observed_windows.inspect)
            entry['minimized'] = bool(host and host.minimized)
            if avatars_hidden or observing or ident in hidden_ids:
                entry['paint'].visible(False)
                continue
            desired = avatar_size(ident, selected)
            full = desired == FULL_SIZE
            active = ident == selected
            if not active:
                entry['docked'] = False
            if entry['size'] != desired:
                entry['size'] = desired
                place_companion(entry, *entry['position'])
                entry['paint'].configure('title', font=('Segoe UI', 9 if full else 6))
                entry['title'].pack_configure(pady=(5, 0) if full else 0)
                entry['paint'].configure('label', font=('Segoe UI', 8 if full else 6))
                if not full:
                    entry['docked'] = False
                    x, y = clamp(*positions[ident], desired, ident)
                    place_companion(entry, x, y)
                elif not active:
                    x, y = clamp(*entry['position'], desired, ident)
                    place_companion(entry, x, y)
            unread = notices.pending(ident)
            stats = (entry['chat'].get('activity') or {}).get('stats') or {}
            level = stats.get('level', 1)
            display_title = f'N{level} · ' + (entry['theme']['name'] + ' · ' if full else '') + entry['chat_title']
            entry['paint'].configure('title', text=display_title[:(22 if full else 10) if unread else (25 if full else 12)])
            progress = stats.get('progress', 0) / stats.get('needed', 100)
            xp_signature = (progress, desired)
            if xp_signature != entry.get('xp_signature'):
                entry['xp_signature'] = xp_signature
                if progress:
                    entry['xp_bar'].place(x=2, rely=1, y=-4, width=max(1, round((desired[0] - 4) * progress)), height=2)
                    entry['xp_bar'].lift()
                else:
                    entry['xp_bar'].place_forget()
            entry['paint'].notice(unread, full)
            border = '#858585' if entry['minimized'] else '#77e4c8' if active else '#46536b'
            if ident == blinking:
                # The newest task or update blinks until it gets attention.
                border = '#ffd166' if blink_on else entry['theme']['background']
            entry['paint'].configure('window', highlightbackground=border, highlightthickness=3 if ident == blinking else 1)
            if active and entry['docked']:
                location = dock_position(host.client, desired, host.dpi) if host and host.visible and not host.minimized else None
                if location:
                    x, y = clamp(*location, desired, ident)
                    place_companion(entry, x, y)
                elif host:
                    # Minimized client coordinates are off-screen. Keep the last
                    # visible position while retaining docking for restoration.
                    x, y = clamp(*entry['position'], desired, ident)
                    place_companion(entry, x, y)
                else:
                    # Keep a closed terminal's avatar clickable for resume.
                    entry['docked'] = False
                    x, y = clamp(*positions[ident], desired, ident)
                    place_companion(entry, x, y)
            state = entry['state']
            now = time.monotonic()
            celebrating = now < entry['celebrate_until'] and not quiet.get() and not last_error
            visual = visual_state(entry['chat'], celebrating=celebrating,
                greeting=now < entry['greet_until'] and not quiet.get(), carried=bool(entry['drag']) and not quiet.get(),
                unavailable=bool(last_error))
            if visual != entry['visual'] or quiet.get() or last_error:
                entry['frame'] = 0
            elif state == 'working' or tick_number % 2 == 0:
                entry['frame'] = (entry['frame'] + 1) % 8
            entry['visual'] = visual
            entry['paint'].configure('picture', image=animation(entry, visual)[0 if full else 1][entry['frame']])
            caption = compact_caption(entry['chat'], full)
            if status_code(entry['chat']) in ('completed', 'resting') and unread:
                caption = '¡Turno listo!' if celebrating else 'Resultado nuevo' if full else 'Nuevo'
            ended = finished_at(entry['chat'])
            if ended and status_code(entry['chat']) in ('completed', 'resting', 'interrupted') and not celebrating:
                ago = ago_text(time.time() - ended, compact=True)
                caption = f'{caption} · {ago}' if full else ago
            if pending and pending[0] == ident:
                caption = 'Abriendo...'
            if bind_request and bind_request[0] == ident:
                caption = 'Elige ventana'
            if entry.get('terminal') and not entry['terminal'].get('live'):
                caption = 'Reabrir CLI' if full else 'CLI cerrado'
            entry['paint'].configure('label', text='Sin conexion' if last_error else caption,
                fg=entry['theme']['notice'] if last_error or unread else entry['theme']['foreground'])
            entry['paint'].visible(True)
        position_group()
        sync_markers()
        try:
            observatory.tick(tick_number)
        except Exception as error:
            # A drawing bug must never stop the tick that drives every avatar.
            observatory_failures[0] += 1
            if observatory_failures[0] == 1:
                print(f'tiamos observatory: {type(error).__name__}: {error}', file=sys.stderr, flush=True)
            observatory.hide()
        if not avatars_hidden and not observing and not inbox.visible() and history_picker.window.state() == 'withdrawn' and tick_number % 2 == 0:
            details.reconcile_pointer()
        if tick_number % 10 == 0:
            details.refresh()
            inbox.refresh()
            group_menu.refresh_indicator()
        if tick_number % 10 == 0:
            status = {
                'running': True, 'heartbeat': time.time(), 'pid': os.getpid(),
                'capabilities': capabilities(native, hotkeys),
                'elevated_observer': reader.elevated.status if reader.elevated else None,
                'chats': len(widgets),
                'working': sum(v['state'] == 'working' for v in widgets.values()),
                'error': last_error, 'focus_error': focus_error, 'selected': selected,
                'layout': layout['mode'], 'layout_area': list(layout_area),
                'hotkeys': hotkeys.labels, 'hotkey_error': hotkeys.error,
                'sizes': {ident: list(v['size']) for ident, v in widgets.items()},
                'docked': {ident: v['docked'] for ident, v in widgets.items()},
                'visible': {ident: v['window'].state() != 'withdrawn' for ident, v in widgets.items()},
                'minimized': {ident: v.get('minimized', False) for ident, v in widgets.items()},
                'windows': {ident: [v['window'].winfo_x(), v['window'].winfo_y()] for ident, v in widgets.items()},
                'details': {'session': details.ident, 'pinned': details.pinned, 'profile': details.profile},
                'attention': {'pending': attention.count(widgets, notices.records), 'visible': inbox.visible()},
                'quiet': quiet.get(),
                'sounds': dict(sounds.status(), paused_by_quiet=quiet.get()),
                'hidden': avatars_hidden,
                'observatory': observatory.status(),
                'context_peer': dict(peers.status(), agents=len((peers.snapshot or {}).get('agents') or []),
                                     messages=len((peers.snapshot or {}).get('messages') or [])),
                'groups': {'active': list(group_order[0]), 'inactive': list(group_order[1]),
                           'divider': divider.visible()},
                'spotlight': spotlight.current,
                'hidden_avatars': sorted(hidden_ids),
                'starred': {ident: dict(starred[ident], **v['starred_marker'].status())
                            for ident, v in widgets.items() if ident in starred},
                'group_menu': {'visible': group_menu.window.state() != 'withdrawn',
                               'position': [group_menu.window.winfo_x(), group_menu.window.winfo_y()],
                               'team': group_menu.summary},
                'themes': themes.themes, 'theme_error': themes.error,
                'statistics': {ident: (v['chat'].get('activity') or {}).get('stats') for ident, v in widgets.items()},
                'theme_file': str(themes.path),
                'companions': {ident: {'accent': v['accent'], 'accessory': v['accessory'],
                    'provider': v['chat'].get('provider', 'codex'), 'background': v['theme']['background'],
                    'visual': v['visual'], 'status': status_code(dict(v['chat'], unavailable=v.get('unavailable'))),
                    'pending_result': notices.pending(ident)} for ident, v in widgets.items()},
                'activity': {ident: {key: (v.get('chat', {}).get('activity') or {}).get(key)
                    for key in ('phase', 'started_at', 'finished_at', 'updated_at', 'action_count', 'verification')} for ident, v in widgets.items()},
            }
            # Disk writes only when the status changed, or every few seconds as a heartbeat.
            comparable = {key: value for key, value in status.items() if key != 'heartbeat'}
            if comparable != last_status[0] or time.time() - last_status[1] >= STATUS_HEARTBEAT_SECONDS:
                atomic_json(STATE / 'status.json', status)
                last_status[0], last_status[1] = comparable, status['heartbeat']

    threading.Thread(target=worker, daemon=True).start()
    root.after(100, tick)
    try:
        root.mainloop()
    finally:
        stop.set()
        sounds.stop()
        hotkeys.close()
        peers.close()
        lock.close()


def edit_themes():
    path = STATE / 'themes.json'
    if not path.exists():
        write_config(path, DEFAULTS)
    open_text(path)


def theme_command(args, parser):
    path = STATE / 'themes.json'
    target = args.target or 'show'
    if target not in ('codex', 'claude', 'show', 'edit', 'reset'):
        parser.error('Usa theme codex|claude|show|edit|reset.')
    if target not in DEFAULTS and any((args.background, args.foreground, args.notice)):
        parser.error('Los colores requieren theme codex o theme claude.')
    if target == 'edit':
        edit_themes()
        return
    config = {} if target == 'reset' else read_config(path)
    if target in DEFAULTS:
        options = config.setdefault(target, {})
        for field in ('background', 'foreground', 'notice'):
            value = getattr(args, field)
            if value == 'auto' and field != 'background':
                options.pop(field, None)
            elif value is not None:
                options[field] = value
        write_config(path, config)
    elif target == 'reset':
        write_config(path, DEFAULTS)
        config = DEFAULTS
    print(str(path))
    print(json.dumps(palettes(config), indent=2))
    print('Los cambios se aplican automaticamente en aproximadamente 1 segundo si los avatares estan encendidos.')


def main():
    parser = argparse.ArgumentParser(description='tiamos (team OS): compañeros flotantes para agentes CLI.')
    parser.add_argument('--version', action='version', version=VERSION)
    parser.add_argument('command', nargs='?', default='toggle', choices=['on', 'off', 'toggle', 'status', 'serve', 'new', 'resume', 'list', 'theme', 'refresh'])
    parser.add_argument('target', nargs='?', help='Carpeta para new; UUID de sesion para resume.')
    parser.add_argument('--all', action='store_true', help='Incluye chats de la app en list para migrarlos al CLI.')
    parser.add_argument('--background', help='Fondo del proveedor en #RRGGBB (theme).')
    parser.add_argument('--foreground', help='Texto en #RRGGBB o auto (theme).')
    parser.add_argument('--notice', help='Avisos en #RRGGBB o auto (theme).')
    args = parser.parse_args()
    if args.command in ('theme', 'refresh'):
        try:
            if args.command == 'theme':
                theme_command(args, parser)
            else:
                config = read_config(STATE / 'themes.json')
                write_config(STATE / 'themes.json', config)
                if not running():
                    print('Colores validados. Se aplicaran al ejecutar tiamos on.')
                    return
                for _ in range(50):
                    status = running() or {}
                    if status.get('themes') == palettes(config) and not status.get('theme_error'):
                        print('Colores recargados sin reiniciar los avatares.')
                        return
                    time.sleep(.1)
                raise ValueError('No se pudo confirmar la recarga. Consulta tiamos status.')
        except (OSError, ValueError) as error:
            raise SystemExit(str(error))
        return
    if args.command == 'serve':
        serve()
        return
    if args.command in ('new', 'resume'):
        try:
            ident = create_session(args.target or os.getcwd()) if args.command == 'new' else args.target
            if not ident:
                parser.error('resume requiere el UUID de la sesion. Consulta tiamos list --all.')
            launch(ident)
            print(f'Codex CLI: {ident}')
        except (OSError, RuntimeError, ValueError) as error:
            raise SystemExit(str(error))
        if not running():
            subprocess.run(app_command('tiamos.py', 'on'), check=True)
        return
    if args.command == 'list':
        reader = Reader(cli_only=not args.all, discover=not args.all)
        try:
            for chat in reader.snapshot():
                print(f'{chat["id"]}  {chat["state"]:8}  {chat["title"]}')
        finally:
            reader.close()
        return
    current = running()
    command = ('off' if current else 'on') if args.command == 'toggle' else args.command
    if command == 'status':
        print(json.dumps(current or {'running': False}, ensure_ascii=False, indent=2))
    elif command == 'off':
        if current:
            (STATE / 'stop').touch()
            for _ in range(40):
                if not running():
                    break
                time.sleep(.1)
            if running():
                raise SystemExit('No se pudo confirmar el apagado. Ejecuta tiamos status.')
        print('tiamos apagado.')
    elif current:
        print('tiamos ya esta encendido.')
    else:
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / 'stop').unlink(missing_ok=True)
        with (STATE / 'app.log').open('a', encoding='utf-8') as log:
            child = subprocess.Popen(app_command('tiamos.py', 'serve', background=True), cwd=BASE,
                                     stdout=log, stderr=log, **background_options())
        for _ in range(60):
            if running():
                print('tiamos encendido. Arrastra los terminales; clic derecho para apagar.')
                return
            time.sleep(.1)
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=5)
        raise SystemExit(f'No se pudo iniciar. Revisa {STATE / "app.log"}')


if __name__ == '__main__':
    main()
