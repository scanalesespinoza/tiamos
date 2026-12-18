"""Full-screen observatory: agents grouped by working directory, with events.

The model half (conditions, event feed and room layout) is independent of Tk
and only interprets the bounded summaries already produced by the readers. It
never reads terminal contents. The view half draws on a single Tk window that
opens full screen and can switch to a regular window.
"""
from __future__ import annotations

from collections import deque
import math
import os
import time

from session_activity import safe_preview, time_text
from session_status import status_code, status_label

QUIET_AFTER = 300
EVENT_LIMIT = 400
TIMELINE_SECONDS = 15 * 60
NO_PROJECT = 'Sin directorio'

# Ordered from most to least urgent; the order drives sorting and room colors.
SEVERITIES = ('intervention', 'problem', 'review', 'active', 'idle', 'offline')
SEVERITY_LABELS = {'intervention': 'Requieren intervención', 'problem': 'Con problemas',
                   'review': 'Resultados por revisar', 'active': 'Trabajando',
                   'idle': 'En descanso', 'offline': 'Cerrados / sin estado'}
SEVERITY_COLORS = {'intervention': '#ff8a5c', 'problem': '#ff6b6b', 'review': '#c2dd7b',
                   'active': '#77e4c8', 'idle': '#869bb2', 'offline': '#5c6778'}
CONDITION_COLORS = {'input': '#ff8a5c', 'error': '#ff6b6b', 'quiet': '#f0bd75', 'interrupted': '#f0bd75',
                    'result': '#c2dd7b', 'working': '#77e4c8', 'tool_wait': '#80bfff', 'delegated': '#b9a2ff',
                    'completed': '#a6c98a', 'resting': '#869bb2', 'closed': '#5c6778',
                    'unknown': '#a0a8b8', 'unavailable': '#a0a8b8'}
EVENT_COLORS = {'ok': '#77e4c8', 'error': '#ff6b6b', 'warn': '#f0bd75', 'attention': '#ff8a5c',
                'info': '#80bfff', 'muted': '#869bb2'}
AREA_COLORS = {'exploration': '#80bfff', 'editing': '#d3a0ff', 'validation': '#77e4c8',
               'delivery': '#ffc275', 'tools': '#869bb2'}


def condition(chat, unread=False, now=None):
    """Return ``(code, severity, reason)`` from explicit evidence only.

    The single time-based observation, a working session without new signals,
    is reported as elapsed silence rather than as a diagnosed stall.
    """
    now = time.time() if now is None else now
    code = status_code(chat)
    activity = chat.get('activity') or {}
    latest = (activity.get('actions') or [{}])[0]
    if code == 'input':
        return 'input', 'intervention', 'Necesita tu respuesta'
    if code in ('unavailable', 'unknown'):
        return code, 'offline', status_label(chat)
    if code == 'closed':
        return 'closed', 'offline', 'CLI cerrado · doble clic para reanudar'
    if code in ('working', 'tool_wait', 'delegated'):
        if latest.get('outcome') == 'error' and code != 'delegated':
            return 'error', 'problem', 'La última herramienta informó un error'
        # Subagents write their own transcripts: their activity is a signal too.
        signals = [value for value in (activity.get('updated_at'), (activity.get('background') or {}).get('updated_at'))
                   if isinstance(value, (int, float)) and math.isfinite(value)]
        updated = max(signals) if signals else None
        if updated is not None and now - updated >= QUIET_AFTER:
            return 'quiet', 'problem', f'Sin señales nuevas hace {time_text(now - updated)}'
        if code == 'delegated':
            from session_status import background_text
            return code, 'active', 'Delegó: ' + background_text(chat)
        return code, 'active', status_label(chat)
    if code == 'interrupted':
        return 'interrupted', 'problem', 'Turno interrumpido'
    if unread:
        return 'result', 'review', 'Resultado nuevo por revisar'
    if code == 'completed' and activity.get('last_completion_error'):
        return 'completed', 'idle', 'Turno terminado tras un error de herramienta'
    return code, 'idle', status_label(chat)


def project_name(chat):
    project = str(chat.get('project') or '').strip()
    return project or NO_PROJECT


def group_by_project(conditions):
    """Group ``{ident: (project, severity, title)}`` into ordered rooms."""
    rooms = {}
    for ident, (project, severity, title) in conditions.items():
        rooms.setdefault(project, []).append((SEVERITIES.index(severity), title.lower(), ident))
    ordered = []
    for project, members in rooms.items():
        members.sort()
        ordered.append((members[0][0], project.lower(), project, [ident for _, _, ident in members]))
    ordered.sort()
    return [(project, idents, SEVERITIES[worst]) for worst, _, project, idents in ordered]


def layout_rooms(groups, width, card, gap=14, header=52, footer=16):
    """Flow rooms left to right. Return ``(rooms, height)``.

    ``rooms`` holds ``(x, y, w, h, [(card_x, card_y), ...])`` per group.
    """
    card_width, card_height = card
    usable = max(card_width + 2 * gap, width - 2 * gap)
    max_columns = max(1, (usable - gap) // (card_width + gap))
    rooms = []
    x = y = gap
    row_height = 0
    for count in groups:
        columns = max(1, min(count, max_columns))
        rows = math.ceil(max(count, 1) / columns)
        room_width = columns * (card_width + gap) + gap
        room_height = header + rows * (card_height + gap) + footer
        if x > gap and x + room_width > usable + gap:
            x, y = gap, y + row_height + gap
            row_height = 0
        cards = [(x + gap + (index % columns) * (card_width + gap),
                  y + header + (index // columns) * (card_height + gap)) for index in range(count)]
        rooms.append((x, y, room_width, room_height, cards))
        x += room_width + gap
        row_height = max(row_height, room_height)
    return rooms, (y + row_height + gap if rooms else 0)


class EventFeed:
    """Derive a bounded event history by comparing successive snapshots."""

    def __init__(self, limit=EVENT_LIMIT):
        self.events = deque(maxlen=limit)
        self.version = 0
        self.known = {}
        self.started = False

    def add(self, at, ident, title, kind, text, tone):
        self.events.append({'at': at, 'id': ident, 'title': title, 'kind': kind, 'text': text, 'tone': tone})
        self.version += 1

    def system(self, text, tone='info', now=None):
        self.add(time.time() if now is None else now, None, 'tiamos', 'system', text, tone)

    def observe(self, chats, now=None):
        now = time.time() if now is None else now
        present = set()
        for chat in chats:
            ident = chat['id']
            present.add(ident)
            title = safe_preview(chat.get('title') or ident[-8:], 60)
            activity = chat.get('activity') or {}
            code = status_code(chat)
            previous = self.known.get(ident)
            running = ((activity.get('background') or {}).get('running') or 0)
            state = {'code': code, 'title': title, 'running': running, 'started_at': activity.get('started_at'),
                     'finished_at': activity.get('finished_at'), 'actions': deque(maxlen=64)}
            if previous:
                state['actions'] = previous['actions']
            actions = [action for action in activity.get('actions') or []
                       if isinstance(action, dict) and isinstance(action.get('at'), (int, float))]
            if previous is None:
                # The first sighting is a baseline: recent actions are kept for
                # the timeline, not announced as new events.
                for action in reversed(actions):
                    key = (action['at'], action.get('label'))
                    state['actions'].append(key)
                    if now - action['at'] <= TIMELINE_SECONDS:
                        self.add(action['at'], ident, title, 'action', action.get('label', 'Acción'),
                                 {'ok': 'ok', 'error': 'error'}.get(action.get('outcome'), 'muted'))
                if self.started:
                    self.add(now, ident, title, 'appeared',
                             f"Nueva sesión en {project_name(chat)}", 'info')
                self.known[ident] = state
                continue
            if state['started_at'] and state['started_at'] != previous['started_at']:
                self.add(state['started_at'], ident, title, 'started', 'Turno iniciado', 'info')
            for action in reversed(actions):
                key = (action['at'], action.get('label'))
                if key in state['actions']:
                    continue
                state['actions'].append(key)
                outcome = action.get('outcome')
                label = action.get('label', 'Acción')
                if outcome == 'error':
                    self.add(action['at'], ident, title, 'action', label + ' · informó un error', 'error')
                else:
                    self.add(action['at'], ident, title, 'action', label, 'ok' if outcome == 'ok' else 'muted')
            if state['finished_at'] and state['finished_at'] != previous['finished_at']:
                if activity.get('phase') == 'Turno interrumpido':
                    self.add(state['finished_at'], ident, title, 'interrupted', 'Turno interrumpido', 'warn')
                else:
                    self.add(state['finished_at'], ident, title, 'completed', 'Turno terminado', 'ok')
            if running > previous.get('running', 0):
                added = running - previous.get('running', 0)
                self.add(now, ident, title, 'delegated',
                         f"Delegó {added} {'tarea' if added == 1 else 'tareas'} en segundo plano · {running} en curso", 'info')
            elif running < previous.get('running', 0):
                done = previous.get('running', 0) - running
                self.add(now, ident, title, 'background_done',
                         f"{done} {'tarea en segundo plano terminó' if done == 1 else 'tareas en segundo plano terminaron'}"
                         + (f' · quedan {running}' if running else ''), 'ok')
            if code != previous['code']:
                if code == 'input':
                    self.add(now, ident, title, 'input', 'Necesita tu respuesta', 'attention')
                elif code == 'tool_wait':
                    self.add(now, ident, title, 'tool_wait', 'Esperando una herramienta', 'info')
                elif code == 'closed':
                    self.add(now, ident, title, 'closed', 'CLI cerrado', 'muted')
                elif previous['code'] == 'closed':
                    self.add(now, ident, title, 'reopened', 'CLI reabierto', 'info')
                elif previous['code'] in ('unavailable', 'unknown') and code not in ('unavailable', 'unknown'):
                    self.add(now, ident, title, 'restored', 'Estado disponible de nuevo', 'info')
            self.known[ident] = state
        for ident in set(self.known) - present:
            gone = self.known.pop(ident)
            self.add(now, ident, gone['title'], 'gone', 'Sesión fuera de observación', 'muted')
        if not self.started:
            self.started = True
            count = len(present)
            self.system(f"Observación iniciada · {count} {'sesión' if count == 1 else 'sesiones'}", now=now)
        return self.version

    def recent(self, limit=200):
        return sorted(self.events, key=lambda event: event['at'], reverse=True)[:limit]

    def lane(self, ident, since):
        return [event for event in self.events if event['id'] == ident and event['at'] >= since]


def area_totals(chats):
    """Sum observed tool outcomes per activity area for a directory."""
    from session_metrics import AREAS
    totals = dict.fromkeys(AREAS, 0)
    for chat in chats:
        areas = (((chat.get('activity') or {}).get('stats') or {}).get('areas') or {})
        for key in totals:
            counts = areas.get(key) or {}
            totals[key] += sum(value for value in counts.values() if isinstance(value, int))
    return totals


ACCESS_COLORS = {'write': '#d3a0ff', 'read': '#80bfff', 'search': '#80dce8', 'run': '#77e4c8'}
ACCESS_LABELS = {'write': 'Escritura', 'read': 'Lectura', 'search': 'Búsqueda', 'run': 'Ejecución'}
OUTSIDE = 'Otras rutas'
MANY_ROOTS = 'Varias unidades'
EXTERNAL = 'Web y MCP'


def short_path(path, home=None):
    home = home or os.path.expanduser('~')
    if path == home or path.startswith(home.rstrip(os.sep) + os.sep):
        return '~' + path[len(home.rstrip(os.sep)):]
    return path


def dominant(counts):
    return max(('write', 'run', 'read', 'search'), key=lambda access: (counts.get(access, 0), access == 'write'))


def _inside(path, folder):
    path, folder = os.path.normcase(path), os.path.normcase(folder)
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def _parts(path, base):
    """Path components below ``base``; absolute components (drive first) otherwise.

    Windows paths on another drive than ``base`` cannot be made relative, and
    ``os.path.relpath``/``commonpath`` raise for them: never let that escape.
    """
    if base:
        try:
            relative = os.path.relpath(path, base)
        except ValueError:
            relative = None
        if relative is not None and relative != os.pardir and not relative.startswith(os.pardir + os.sep):
            return [part for part in relative.split(os.sep) if part and part != os.curdir]
    drive, tail = os.path.splitdrive(path)
    return [drive + os.sep if drive else os.sep] + [part for part in tail.split(os.sep) if part]


def build_map(sessions, per_project=14, outside=8, external=6, isdir=None):
    """Lay out a filesystem tree of working directories and touched resources.

    ``sessions`` holds ``{'id', 'cwd', 'resources'}``. Returns ``(nodes, depth,
    rows, anchors)``: nodes in drawing order with ``key, label, kind, depth,
    row, parent``, the deepest column, the row count, and per session the
    project node key plus the displayed node keys of its latest resources.
    """
    isdir = isdir or (lambda path: False)
    projects = []
    for session in sessions:
        cwd = session.get('cwd') or ''
        cwd = os.path.normpath(cwd) if os.path.isabs(cwd) else ''
        if cwd and cwd not in projects:
            projects.append(cwd)
    merged = {}
    for session in sessions:
        for item in session.get('resources') or []:
            key = item.get('path')
            if not isinstance(key, str) or not isinstance(item.get('last_at'), (int, float)):
                continue
            entry = merged.setdefault(key, {'path': key, 'kind': item.get('kind', 'file'), 'last_at': 0,
                                            'errors': 0, 'sensitive': bool(item.get('sensitive')),
                                            'sessions': set(), 'counts': dict.fromkeys(ACCESS_COLORS, 0)})
            entry['sessions'].add(session['id'])
            entry['errors'] += int(item.get('errors') or 0)
            for access in ACCESS_COLORS:
                entry['counts'][access] += int(item.get(access) or 0)
            if item['last_at'] >= entry['last_at']:
                entry['last_at'], entry['last_access'] = item['last_at'], item.get('last_access', 'read')
    owners = {project: [] for project in projects}
    loose, services = [], []
    for entry in merged.values():
        if entry['kind'] in ('web', 'mcp'):
            services.append(entry)
            continue
        owner = max((project for project in projects if _inside(entry['path'], project)), key=len, default=None)
        (owners[owner] if owner else loose).append(entry)
    if len(projects) > 1:
        try:
            root = os.path.commonpath(projects)
        except ValueError:
            root = ''  # Projects on different drives share no root.
    elif projects:
        root = os.path.dirname(projects[0]) or projects[0]
    else:
        root = ''
    nodes, index = [], {}

    def add(key, label, kind, depth, parent, entry=None, **extra):
        node = {'key': key, 'label': label, 'kind': kind, 'depth': depth, 'parent': parent, 'row': 0.0,
                'children': [], 'last_at': 0, 'errors': 0, 'sessions': set(), 'sensitive': False,
                'counts': dict.fromkeys(ACCESS_COLORS, 0), 'hidden': 0, 'path': key, **extra}
        if entry:
            node.update(last_at=entry['last_at'], errors=entry['errors'], sessions=set(entry['sessions']),
                        sensitive=entry['sensitive'], counts=dict(entry['counts']),
                        last_access=entry.get('last_access', 'read'))
        nodes.append(node)
        index[key] = node
        if parent is not None:
            index[parent]['children'].append(key)
        return node

    def tree(entries, top, base, depth, limit, label_path, merge_files=False):
        chosen = sorted(entries, key=lambda entry: entry['last_at'], reverse=True)
        index[top]['hidden'] = max(0, len(chosen) - limit)
        trie = {}
        for entry in chosen[:limit]:
            if entry['path'] == base:
                node = index[top]
                node.update(last_at=max(node['last_at'], entry['last_at']), errors=node['errors'] + entry['errors'],
                            last_access=entry.get('last_access', 'read'))
                node['sessions'] |= entry['sessions']
                for access, value in entry['counts'].items():
                    node['counts'][access] += value
                continue
            cursor = trie
            for part in _parts(entry['path'], base):
                cursor = cursor.setdefault(part, {})
            cursor[''] = entry

        def walk(branch, parent, path, level):
            for name in sorted(branch, key=lambda part: (not any(k for k in branch[part] if k), part.lower())):
                if name == '':
                    continue
                child, label, full = branch[name], name, os.path.join(path, name)
                # Collapse chains of directories that hold only one directory.
                while '' not in child and len(child) == 1:
                    (only, grand), = child.items()
                    if '' in grand and len(grand) == 1 and not merge_files:
                        break
                    label, full, child = label + os.sep + only, os.path.join(full, only), grand
                entry = child.get('')
                folder = any(key for key in child if key) or (entry and (entry.get('last_access') == 'search'
                                                                          or isdir(full)))
                add(full, label_path(full, label, parent), 'dir' if folder else 'file', level, parent, entry)
                walk(child, full, full, level + 1)

        walk(trie, top, base, depth + 1)

    if root or projects:
        add('root:' + root, short_path(root) if root else MANY_ROOTS if len(projects) > 1 else NO_PROJECT, 'root', 0, None)
    for project in projects:
        parts = _parts(project, root) if root and project != root else []
        label = os.sep.join(parts) if parts and not parts[0].endswith(os.sep) else os.path.basename(project) or project
        add(project, label, 'project', 1, 'root:' + root)
        tree(owners[project], project, project, 1, per_project, lambda full, label, parent: label)
    if loose:
        top = add('outside:', OUTSIDE, 'group', 1 if nodes else 0, 'root:' + root if nodes else None)
        tree(loose, top['key'], '', top['depth'], outside,
             lambda full, label, parent: short_path(full) if parent == top['key'] else label, merge_files=True)
    if services:
        top = add('services:', EXTERNAL, 'group', 1 if nodes else 0, 'root:' + root if nodes else None)
        chosen = sorted(services, key=lambda entry: entry['last_at'], reverse=True)
        top['hidden'] = max(0, len(chosen) - external)
        for entry in chosen[:external]:
            add(entry['path'], entry['path'].split(':', 1)[1], entry['kind'], top['depth'] + 1, top['key'], entry)
    # Tidy layout: leaves take consecutive rows, parents center on children.
    rows = 0
    order = []

    def place(key):
        nonlocal rows
        node = index[key]
        order.append(node)
        if node['children']:
            for child in node['children']:
                place(child)
            first, last = index[node['children'][0]], index[node['children'][-1]]
            node['row'] = (first['row'] + last['row']) / 2
        else:
            node['row'] = rows
            rows += 1

    for node in [node for node in nodes if node['parent'] is None]:
        place(node['key'])
    anchors = {}
    for session in sessions:
        cwd = os.path.normpath(session['cwd']) if os.path.isabs(session.get('cwd') or '') else ''
        trail = []
        for item in sorted(session.get('resources') or [], key=lambda item: item.get('last_at') or 0, reverse=True):
            key = item.get('path')
            while isinstance(key, str) and key not in index and key not in (os.sep, ''):
                parent = os.path.dirname(key)
                key = parent if parent != key else ''
            if key in index and key not in trail and key != cwd:
                trail.append(key)
            if len(trail) >= 4:
                break
        anchors[session['id']] = {'project': cwd if cwd in index else None, 'trail': trail}
    return order, max((node['depth'] for node in nodes), default=0), rows, anchors


BG = '#0f141d'
PANEL = '#161d29'
CARD = '#1c2534'
TEXT = '#e0e8f3'
MUTED = '#8a98ad'
FONT = 'Segoe UI'
NORMAL_CARD = (300, 196)
VIEWS = (('rooms', 'Salas'), ('map', 'Mapa de archivos'), ('network', 'Red de agentes'), ('factory', 'Fábrica'))
COMPACT_CARD = (232, 150)


def round_rect(canvas, x1, y1, x2, y2, radius=10, **options):
    r = max(0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
              x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return canvas.create_polygon(points, smooth=True, **options)


def clip(text, limit):
    text = str(text or '')
    return text if len(text) <= limit else text[:max(1, limit - 1)].rstrip() + '…'


def blend(color, background, amount):
    """Mix two #rrggbb colors; Tk stipples are unavailable on Windows and macOS."""
    first = [int(color[index:index + 2], 16) for index in (1, 3, 5)]
    second = [int(background[index:index + 2], 16) for index in (1, 3, 5)]
    return '#' + ''.join(f'{round(a * amount + b * (1 - amount)):02x}' for a, b in zip(first, second))


_fonts = {}


def font(size, weight='normal'):
    import tkinter.font as tkfont
    key = (size, weight)
    if key not in _fonts:
        _fonts[key] = tkfont.Font(family=FONT, size=size, weight=weight)
    return _fonts[key]


def fit(text, width, size, weight='normal'):
    """Truncate to the pixel width the rendered font actually needs."""
    text = str(text or '')
    measure = font(size, weight).measure
    if measure(text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if measure(text[:middle].rstrip() + '…') <= width:
            low = middle
        else:
            high = middle - 1
    return text[:low].rstrip() + '…' if low else ''


class ObservatoryWindow:
    def __init__(self, root, entries, *, pending=lambda ident: False, open_session=lambda ident: None,
                 acknowledge_session=lambda ident: None, on_visibility=lambda visible: None,
                 hotkeys=lambda: {}, available=lambda: True, settings=None, save_settings=lambda data: None,
                 input_since=lambda: {}, spotlight=lambda: None, attend=lambda ident: None, peers=None):
        self.input_since, self.spotlight, self.attend = input_since, spotlight, attend
        self.peers = peers
        self.metrics = None  # factory productivity file, opened on first use of the Fábrica view
        self.answer_window = None  # the open answer draft, if any (never replaced while open)
        self.selected_peer = None
        self.spotlight_id = None
        self.spinners, self.waiting_dots = [], []
        self.root, self.entries = root, entries
        self.settings = dict(settings or {}) if isinstance(settings, dict) else {}
        self.save_settings = save_settings
        self.monitors = []
        self.monitor = 0
        self.pending, self.open_session = pending, open_session
        self.acknowledge_session, self.on_visibility = acknowledge_session, on_visibility
        self.hotkeys, self.available = hotkeys, available
        self.feed = EventFeed()
        self.window = None
        self.fullscreen = self.settings.get('fullscreen', True) is not False
        self.view = None
        self.selected = None
        self.selected_node = None
        self.tabs = []
        self.folders = {}
        self.sprites = {}
        self.animated = []
        self.pulsing = []
        self.hits = []
        self.dirty = True
        self.feed_version = -1
        self.last_observed = None
        self.map_index = {}
        self.detail_signature = None
        self.scroll = 0

    # Model ---------------------------------------------------------------
    def observe(self, chats, now=None):
        self.feed.observe(chats, now)
        self.last_observed = time.time()
        self.dirty = True

    def visible(self):
        return self.window is not None and self.window.state() != 'withdrawn'

    def current_view(self):
        # Full screen favors the rooms overview; the window favors the map.
        return self.view or ('rooms' if self.fullscreen else 'map')

    def toggle_view(self, _event=None):
        views = [view for view, _label in VIEWS]
        self.view = views[(views.index(self.current_view()) + 1) % len(views)]
        self.scroll = 0
        self.dirty = True
        return 'break'

    def set_view(self, view):
        if view != self.current_view():
            self.view, self.scroll, self.dirty = view, 0, True

    def status(self):
        return {'visible': self.visible(), 'fullscreen': self.fullscreen if self.visible() else False,
                'monitor': self.monitor + 1 if self.visible() else None, 'monitors': len(self.monitors),
                'view': self.current_view() if self.visible() else None,
                'selected': self.selected, 'events': len(self.feed.events)}

    def conditions(self, now):
        result = {}
        for ident, entry in self.entries.items():
            chat = dict(entry.get('chat') or {}, unavailable=entry.get('unavailable'))
            result[ident] = condition(chat, self.pending(ident), now)
        return result

    # Window lifecycle ------------------------------------------------------
    def toggle(self):
        self.hide() if self.visible() else self.show()

    def show(self):
        if self.window is None:
            self._build()
        self._refresh_monitors()
        self.monitor = self._preferred_monitor()
        self.window.deiconify()
        self.window.update_idletasks()
        self._apply_mode()
        self.window.lift()
        self.window.focus_force()
        self.dirty = True
        self.on_visibility(True)
        self.render(0)

    def hide(self):
        if self.visible():
            if not self.fullscreen:
                self._refresh_monitors()
                self.monitor = self._window_monitor()
            self._remember()
            self.window.attributes('-fullscreen', False)
            self.window.withdraw()
            # Sprites are rebuilt on demand; a closed observatory holds none.
            self.sprites.clear()
            self.animated, self.pulsing, self.spinners, self.waiting_dots = [], [], [], []
            self.dirty = True
            self.on_visibility(False)
        return 'break'

    def toggle_fullscreen(self, _event=None):
        if not self.fullscreen:
            # Enter full screen on the monitor where the window was left.
            self._refresh_monitors()
            self.monitor = self._window_monitor()
        self.fullscreen = not self.fullscreen
        self.view = None
        self.scroll = 0
        self._apply_mode()
        self._remember()
        self.dirty = True
        return 'break'

    def _refresh_monitors(self):
        from avatar_layout import monitor_areas
        try:
            self.monitors = monitor_areas()
        except Exception:
            self.monitors = []
        if not self.monitors:
            self.monitors = [(0, 0, self.window.winfo_screenwidth(), self.window.winfo_screenheight())]
        self.monitor = min(self.monitor, len(self.monitors) - 1)

    def _preferred_monitor(self):
        from avatar_layout import monitor_index
        saved = self.settings.get('monitor')
        if isinstance(saved, list) and tuple(saved) in self.monitors:
            return self.monitors.index(tuple(saved))
        pointer = self.window.winfo_pointerxy()
        return monitor_index(self.monitors, pointer)

    def _window_monitor(self):
        from avatar_layout import monitor_index
        window = self.window
        center = (window.winfo_rootx() + window.winfo_width() // 2, window.winfo_rooty() + window.winfo_height() // 2)
        return monitor_index(self.monitors, center)

    def _remember(self):
        self.settings = {'monitor': list(self.monitors[self.monitor]) if self.monitors else None,
                         'fullscreen': self.fullscreen}
        try:
            self.save_settings(dict(self.settings))
        except Exception:
            pass

    def move_to(self, index):
        if not self.visible():
            return 'break'
        self._refresh_monitors()
        if not self.fullscreen:
            self.monitor = self._window_monitor()
        index %= len(self.monitors)
        if index != self.monitor:
            self.monitor = index
            self._apply_mode()
            self._remember()
            self.dirty = True
        return 'break'

    def step_monitor(self, direction):
        self._refresh_monitors()
        current = self.monitor if self.fullscreen else self._window_monitor()
        return self.move_to(current + direction)

    def _apply_mode(self):
        if not self.monitors:
            self._refresh_monitors()
        left, top, right, bottom = self.monitors[self.monitor]
        if self.fullscreen:
            # The window manager fills the monitor that holds the window, so
            # leave full screen, move, and only then ask for it again.
            self.window.attributes('-fullscreen', False)
            self.window.geometry(f'{right - left}x{bottom - top}{left:+d}{top:+d}')
            self.window.update_idletasks()
            self.window.after(60, lambda: self.visible() and self.fullscreen
                              and self.window.attributes('-fullscreen', True))
        else:
            self.window.attributes('-fullscreen', False)
            width, height = int((right - left) * .82), int((bottom - top) * .84)
            x, y = left + (right - left - width) // 2, top + (bottom - top - height) // 2
            self.window.geometry(f'{width}x{height}{x:+d}{y:+d}')

    def _build(self):
        import tkinter as tk
        window = self.window = tk.Toplevel(self.root)
        window.withdraw()
        window.title('tiamos · Observatorio de agentes')
        window.configure(bg=BG)
        window.minsize(900, 560)
        window.protocol('WM_DELETE_WINDOW', self.hide)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(1, weight=1)
        from canvas_pool import CanvasPool
        # Pooled canvases: redrawing from scratch leaks native memory in Tk 9.
        self.header = CanvasPool(tk.Canvas(window, height=86, bg=BG, highlightthickness=0))
        self.header.grid(row=0, column=0, columnspan=2, sticky='ew')
        self.body = CanvasPool(tk.Canvas(window, bg=BG, highlightthickness=0))
        self.body.grid(row=1, column=0, sticky='nsew', padx=(12, 6))
        side = tk.Frame(window, bg=PANEL, width=400)
        side.grid(row=1, column=1, rowspan=2, sticky='ns', padx=(6, 12), pady=(0, 12))
        side.grid_propagate(False)
        side.rowconfigure(3, weight=1)
        side.columnconfigure(0, weight=1)
        title = dict(bg=PANEL, fg=MUTED, font=(FONT, 9, 'bold'), anchor='w', padx=12)
        tk.Label(side, text='SELECCIÓN', **title).grid(row=0, column=0, sticky='ew', pady=(10, 2))
        text = dict(bg=PANEL, fg=TEXT, relief='flat', borderwidth=0, highlightthickness=0, wrap='word',
                    padx=12, pady=4, cursor='arrow', font=(FONT, 10))
        self.detail = tk.Text(side, height=17, **text)
        self.detail.grid(row=1, column=0, sticky='ew')
        tk.Label(side, text='EVENTOS DE LAS SESIONES', **title).grid(row=2, column=0, sticky='ew', pady=(10, 2))
        self.events = tk.Text(side, **dict(text, font=(FONT, 9)))
        self.events.grid(row=3, column=0, sticky='nsew', pady=(0, 10))
        for widget in (self.detail, self.events):
            widget.tag_configure('heading', font=(FONT, 12, 'bold'))
            widget.tag_configure('label', foreground=MUTED, font=(FONT, 8, 'bold'), spacing1=6)
            widget.tag_configure('muted', foreground=MUTED)
            widget.tag_configure('time', foreground=MUTED, font=(FONT, 8))
            for name, color in {**EVENT_COLORS, **CONDITION_COLORS}.items():
                widget.tag_configure('c-' + name, foreground=color)
            widget.configure(state='disabled')
        self.timeline = CanvasPool(tk.Canvas(window, height=176, bg=PANEL, highlightthickness=0))
        self.timeline.grid(row=2, column=0, sticky='ew', padx=(12, 6), pady=(8, 12))
        for sequence in ('<Escape>', '<Control-Alt-f>', '<Control-Alt-F>'):
            window.bind(sequence, lambda _event: self.hide())
        window.bind('<F11>', self.toggle_fullscreen)
        for sequence in ('<m>', '<M>'):
            window.bind(sequence, self.toggle_view)
        window.bind('<Shift-Left>', lambda _event: self.step_monitor(-1))
        window.bind('<Shift-Right>', lambda _event: self.step_monitor(1))
        for number in range(1, 10):
            window.bind(str(number), lambda _event, index=number - 1:
                        self.move_to(index) if index < len(self.monitors) else 'break')
        self.header.bind('<Button-1>', self._header_click)
        self.body.bind('<Configure>', lambda _event: self._mark())
        self.timeline.bind('<Configure>', lambda _event: self._mark())
        self.body.bind('<Button-1>', lambda event: self._click(event, False))
        self.body.bind('<Double-Button-1>', lambda event: self._click(event, True))
        self.body.bind('<Button-3>', self._context)
        for sequence, step in (('<Button-4>', -1), ('<Button-5>', 1)):
            self.body.bind(sequence, lambda _event, step=step: self._scroll(step))
        self.body.bind('<MouseWheel>', lambda event: self._scroll(-1 if event.delta > 0 else 1))
        self.menu = tk.Menu(window, tearoff=False)

    def _mark(self):
        self.dirty = True

    def _scroll(self, step):
        self.scroll = max(0, self.scroll + step * 60)
        # Redraw now, so hit boxes always match what is on screen.
        self.render(0)
        return 'break'

    def _hit(self, event):
        y = event.y + self.scroll
        for x1, y1, x2, y2, ident in reversed(self.hits):
            if x1 <= event.x <= x2 and y1 <= y <= y2:
                return ident
        return None

    def _header_click(self, event):
        for x1, y1, x2, y2, view in self.tabs:
            if x1 <= event.x <= x2 and y1 <= event.y <= y2:
                if view == 'monitor':
                    self.step_monitor(1)
                else:
                    self.set_view(view)

    def _click(self, event, double):
        ident = self._hit(event)
        if isinstance(ident, tuple) and ident[0] == 'supervise':
            self.selected_peer = ('request',) + ident[2:5]
            self.dirty = True
            self._answer_dialog(ident[2], ident[3], ident[4], ident[1])
            return
        if isinstance(ident, tuple) and ident[0] == 'peer':
            self.selected_peer = ident[1:]
            self.dirty = True
            return
        if isinstance(ident, tuple):
            self.selected_node = ident[1]
            self.dirty = True
            return
        if ident is None or ident not in self.entries:
            return
        self.selected = ident
        self.selected_node = None
        self.attend(ident)
        self.dirty = True
        if double:
            self.hide()
            self.open_session(ident)

    def _context(self, event):
        ident = self._hit(event)
        if isinstance(ident, tuple) or ident is None or ident not in self.entries:
            return
        self.selected = ident
        self.dirty = True
        self.menu.delete(0, 'end')
        title = safe_preview((self.entries[ident].get('chat') or {}).get('title') or ident[-8:], 50)
        self.menu.add_command(label=title, state='disabled')
        self.menu.add_separator()
        self.menu.add_command(label='Ir a la terminal', command=lambda: (self.hide(), self.open_session(ident)))
        self.menu.add_command(label='Marcar avisos como vistos', command=lambda: self.acknowledge_session(ident))
        self.menu.add_separator()
        self.menu.add_command(label='Ventana / pantalla completa', accelerator='F11', command=self.toggle_fullscreen)
        if len(self.monitors) > 1:
            current = self.monitor if self.fullscreen else self._window_monitor()
            for index in range(len(self.monitors)):
                self.menu.add_command(label=f'Mover a la pantalla {index + 1}', accelerator=str(index + 1),
                                      state='disabled' if index == current else 'normal',
                                      command=lambda index=index: self.move_to(index))
        self.menu.add_command(label='Cerrar observatorio', accelerator='Esc', command=self.hide)
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    # Rendering -------------------------------------------------------------
    def tick(self, number):
        if not self.visible():
            return
        if self.dirty or number % 10 == 0:
            self.render(number)
            return
        if number % 2 == 0:
            frame = (number // 2) % 8
            for item, frames, moving in self.animated:
                self.body.itemconfigure(item, image=frames[frame if moving else 0])
        for canvas, item in self.spinners:
            canvas.itemconfigure(item, start=(number * 36) % 360)
        if number % 3 == 0:
            step = (number // 3) % 3
            for canvas, items, color in self.waiting_dots:
                for index, item in enumerate(items):
                    canvas.itemconfigure(item, fill=color if index == step else '#3a4860')
        if number % 4 == 0:
            phase = (number // 4) % 2
            for canvas, item, colors in self.pulsing:
                canvas.itemconfigure(item, outline=colors[phase])

    def render(self, number):
        self.dirty = False
        now = time.time()
        conditions = self.conditions(now)
        if self.selected not in self.entries:
            ranked = sorted(conditions, key=lambda ident: SEVERITIES.index(conditions[ident][1]))
            self.selected = ranked[0] if ranked else None
        self.pulsing, self.spinners, self.waiting_dots = [], [], []
        self._header(conditions, now)
        self.header.end()
        if self.current_view() == 'map':
            self._map(conditions, now, number)
        elif self.current_view() == 'network':
            self._network(now, number)
        elif self.current_view() == 'factory':
            self._factory(now)
        else:
            self._rooms(conditions, now, number)
        self.body.end()
        self._timeline(conditions, now)
        self.timeline.end()
        self._detail(conditions, now)
        self._events()

    def _header(self, conditions, now):
        canvas = self.header
        canvas.delete('all')
        width = max(canvas.winfo_width(), 900)
        canvas.create_text(24, 26, text='tiamos · Observatorio de agentes', anchor='w', fill=TEXT,
                           font=(FONT, 18, 'bold'))
        hotkeys = self.hotkeys() or {}
        hints = ['Esc cerrar', 'F11 ventana / pantalla completa', 'M cambia de vista', 'Doble clic: ir a la terminal',
                 'Clic derecho: acciones']
        if hotkeys.get('observatory'):
            hints.insert(1, hotkeys['observatory'] + ' alternar')
        if hotkeys.get('toggle_visibility'):
            hints.append(hotkeys['toggle_visibility'] + ' avatares flotantes')
        if len(self.monitors) > 1:
            hints.insert(3, 'Shift+←/→ cambiar de pantalla')
        observed = self._freshness(len(conditions), now)
        room = width - 48 - font(9).measure(observed) - 24
        canvas.create_text(24, 54, text=fit('  ·  '.join(hints), room, 9), anchor='w', fill=MUTED, font=(FONT, 9))
        canvas.create_text(width - 24, 26, text=time.strftime('%H:%M:%S'), anchor='e', fill=TEXT,
                           font=(FONT, 18, 'bold'))
        stale = not self.available() or self.last_observed is None or now - self.last_observed > 10
        live_color = SEVERITY_COLORS['problem'] if not self.available() else '#f0bd75' if stale else SEVERITY_COLORS['active']
        canvas.create_text(width - 24, 54, text=observed, anchor='e', fill=live_color if stale else MUTED, font=(FONT, 9))
        dot_x = width - 24 - font(9).measure(observed) - 12
        dot = canvas.create_oval(dot_x - 4, 50, dot_x + 4, 58, fill=live_color, outline='')
        if not stale:
            self.pulsing.append((canvas, dot, (live_color, BG)))
        counts = {severity: 0 for severity in SEVERITIES}
        for _code, severity, _reason in conditions.values():
            counts[severity] += 1
        x = 24 + font(18, 'bold').measure('tiamos · Observatorio de agentes') + 32
        for severity in SEVERITIES:
            if not counts[severity]:
                continue
            label = f'{SEVERITY_LABELS[severity]} {counts[severity]}'
            chip_width = 34 + font(9, 'bold').measure(label)
            if x + chip_width > width - 24 - font(18, 'bold').measure('00:00:00') - (680 if len(self.monitors) > 1 else 540):
                break
            color = SEVERITY_COLORS[severity]
            chip = round_rect(canvas, x, 12, x + chip_width, 40, 12, fill=CARD,
                              outline=color if counts[severity] else '#2a3546', width=2)
            canvas.create_oval(x + 10, 22, x + 18, 30, fill=color if counts[severity] else '#2a3546', outline='')
            canvas.create_text(x + 24, 26, text=label, anchor='w', font=(FONT, 9, 'bold'),
                               fill=TEXT if counts[severity] else MUTED)
            if severity == 'intervention' and counts[severity]:
                self.pulsing.append((canvas, chip, (color, '#ffffff')))
            x += chip_width + 8
        self.tabs = []
        tab_x = width - 24 - font(18, 'bold').measure('00:00:00') - 24
        for view, label in reversed(VIEWS):
            tab_width = font(9, 'bold').measure(label) + 24
            tab_x -= tab_width
            active = view == self.current_view()
            round_rect(canvas, tab_x, 12, tab_x + tab_width, 40, 12, fill='#2b3a52' if active else CARD,
                       outline='#77e4c8' if active else '#2a3546', width=2)
            canvas.create_text(tab_x + tab_width / 2, 26, text=label, font=(FONT, 9, 'bold'),
                               fill=TEXT if active else MUTED)
            self.tabs.append((tab_x, 12, tab_x + tab_width, 40, view))
            tab_x -= 6
        if len(self.monitors) > 1:
            label = f'Pantalla {self.monitor + 1} de {len(self.monitors)}  ⇄'
            tab_width = font(9, 'bold').measure(label) + 24
            tab_x -= tab_width + 6
            round_rect(canvas, tab_x, 12, tab_x + tab_width, 40, 12, fill=CARD, outline='#80bfff', width=2)
            canvas.create_text(tab_x + tab_width / 2, 26, text=label, font=(FONT, 9, 'bold'), fill=TEXT)
            self.tabs.append((tab_x, 12, tab_x + tab_width, 40, 'monitor'))
        self.chip_limit = tab_x
        canvas.create_line(16, 84, width - 16, 84, fill='#243044')

    def _freshness(self, count, now):
        """Say plainly whether the view is live, so a quiet team is not mistaken for a frozen view."""
        if not self.available():
            return 'Sin conexión con los lectores'
        sessions = f"{count} {'sesión' if count == 1 else 'sesiones'}"
        if self.last_observed is None:
            return sessions + ' · esperando datos'
        age = max(0, int(now - self.last_observed))
        if age > 10:
            return f'{sessions} · sin datos nuevos hace {time_text(age)}'
        return f'{sessions} · en vivo · datos de hace {age} s'

    def _sprite(self, ident, entry, visual, compact, size=None):
        from avatar_personality import render_frames
        from PIL import Image, ImageTk
        size = size or ((88, 57) if compact else (120, 78))
        key = (ident, visual, entry.get('accent'), entry.get('accessory'), size)
        if key not in self.sprites:
            if len(self.sprites) > 240:
                self.sprites.clear()
            frames = render_frames(visual, entry.get('accent', '#77e4c8'), entry.get('accessory', 0), CARD)
            self.sprites[key] = [ImageTk.PhotoImage(frame.resize(size, Image.Resampling.LANCZOS),
                                                    master=self.window) for frame in frames]
        return self.sprites[key]

    def _rooms(self, conditions, now, number):
        from session_details import details_text
        from avatar_personality import visual_state
        canvas = self.body
        canvas.delete('all')
        self.animated, self.hits = [], []
        width, height = max(canvas.winfo_width(), 400), max(canvas.winfo_height(), 300)
        rows = sorted(((SEVERITIES.index(severity), ident, reason, code)
                       for ident, (code, severity, reason) in conditions.items()
                       if severity in ('intervention', 'problem', 'review')))
        newest = self.spotlight()
        if newest in conditions:
            # The newest update always leads the strip, even when its card is
            # in a section further down.
            from avatar_order import ago_text, finished_at
            chat = dict(self.entries[newest].get('chat') or {}, unavailable=self.entries[newest].get('unavailable'))
            ended = finished_at(chat)
            reason = 'terminó ' + ago_text(now - ended, compact=True) if ended else conditions[newest][2]
            rows = [row for row in rows if row[1] != newest]
            rows.insert(0, (-1, newest, reason, 'spotlight'))
        top = 8 - self.scroll
        canvas.create_text(12, top + 10, anchor='w', fill=MUTED, font=(FONT, 9, 'bold'),
                           text='ATENCIÓN')
        if not rows:
            canvas.create_text(90, top + 10, anchor='w', fill=SEVERITY_COLORS['active'], font=(FONT, 10),
                               text='Ningún agente requiere tu intervención en este momento.')
            strip = 30
        else:
            x, y = 12, top + 24
            for _rank, ident, reason, code in rows:
                chat = (self.entries[ident].get('chat') or {})
                label = fit(safe_preview(chat.get('title') or ident[-8:], 60), 220, 9)
                text = fit(f'★ Más reciente · {label} · {reason}' if code == 'spotlight' else f'{label} · {reason}', 440, 9)
                item_width = 40 + font(9).measure(text)
                if x + item_width > width - 12:
                    x, y = 12, y + 38
                color = '#ffd166' if code == 'spotlight' else CONDITION_COLORS.get(code, SEVERITY_COLORS['problem'])
                box = round_rect(canvas, x, y, x + item_width, y + 30, 10, fill=CARD, outline=color, width=2)
                if code == 'spotlight':
                    self.pulsing.append((canvas, box, (color, CARD)))
                canvas.create_oval(x + 10, y + 11, x + 18, y + 19, fill=color, outline='')
                canvas.create_text(x + 26, y + 15, text=text, anchor='w', fill=TEXT, font=(FONT, 9))
                self.hits.append((x, y + self.scroll, x + item_width, y + 30 + self.scroll, ident))
                if code == 'input':
                    self.pulsing.append((canvas, box, (color, '#ffffff')))
                x += item_width + 8
            strip = y + 38 - top
        offset = top + strip + 4
        from avatar_order import groups as activity_groups
        chats = {ident: dict(self.entries[ident].get('chat') or {}, unavailable=self.entries[ident].get('unavailable'))
                 for ident in conditions}
        active, inactive, times = activity_groups(chats, self.input_since())
        spotlight = self.spotlight()
        sections = []
        for title, members in (('ACTIVOS', active), ('INACTIVOS', inactive)):
            if not members:
                continue
            # Rooms by directory, newest member first; cards newest first.
            rooms_by_project = {}
            for ident in members:
                rooms_by_project.setdefault(project_name(chats[ident]), []).append(ident)
            ordered = sorted(rooms_by_project.items(), key=lambda item: (-times[item[1][0]], item[0].lower()))
            sections.append((title, [(project, idents, SEVERITIES[min(SEVERITIES.index(conditions[ident][1])
                                                                      for ident in idents)])
                                     for project, idents in ordered]))
        compact = False
        planned = [layout_rooms([len(idents) for _p, idents, _w in groups], width, NORMAL_CARD)
                   for _title, groups in sections]
        total = sum(height_ + 30 for _rooms, height_ in planned)
        if total > height - strip and len(conditions) > 1:
            compact = True
            planned = [layout_rooms([len(idents) for _p, idents, _w in groups], width, COMPACT_CARD)
                       for _title, groups in sections]
            total = sum(height_ + 30 for _rooms, height_ in planned)
        card_width, card_height = COMPACT_CARD if compact else NORMAL_CARD
        self.spotlight_id = spotlight
        if not sections:
            canvas.create_text(width // 2, offset + 120, fill=MUTED, font=(FONT, 13),
                               text='Abre Codex o Claude CLI para ver a tus agentes trabajar aquí.')
        section_top = offset
        for (title, groups), (rooms, section_height) in zip(sections, planned):
            count = sum(len(idents) for _p, idents, _w in groups)
            canvas.create_text(14, section_top + 12, anchor='w', fill=TEXT if title == 'ACTIVOS' else MUTED,
                               font=(FONT, 10, 'bold'), text=f'{title} · {count}')
            canvas.create_line(30 + font(10, 'bold').measure(f'{title} · {count}'), section_top + 12, width - 14,
                               section_top + 12, fill='#243044')
            offset = section_top + 26
            for (project, idents, worst), (rx, ry, rw, rh, cards) in zip(groups, rooms):
                ry += offset
                color = SEVERITY_COLORS[worst]
                # A folder: tab plus body, outlined with the most urgent member state.
                canvas.create_polygon(rx, ry + 12, rx + 14, ry, rx + 170, ry, rx + 184, ry + 12,
                                      fill='#1a2433', outline=color, width=2)
                room = round_rect(canvas, rx, ry + 12, rx + rw, ry + rh, 12, fill=PANEL, outline=color, width=2)
                if worst == 'intervention':
                    self.pulsing.append((canvas, room, (color, '#ffffff')))
                canvas.create_rectangle(rx + 14, ry + 18, rx + 32, ry + 32, fill=color, outline='')
                canvas.create_rectangle(rx + 14, ry + 15, rx + 22, ry + 18, fill=color, outline='')
                members = [(self.entries[ident].get('chat') or {}) for ident in idents]
                busy = sum(conditions[ident][1] in ('active', 'problem', 'intervention') for ident in idents)
                totals = area_totals(members)
                total_actions = sum(totals.values())
                bars = bool(total_actions and rw > 300)
                canvas.create_text(rx + 40, ry + 25, text=fit(project, rw - (230 if bars else 56), 11, 'bold'),
                                   anchor='w', fill=TEXT, font=(FONT, 11, 'bold'))
                canvas.create_text(rx + 40, ry + 42, anchor='w', fill=MUTED, font=(FONT, 8),
                                   text=f"{len(idents)} {'agente' if len(idents) == 1 else 'agentes'} · {busy} activos")
                if bars:
                    from session_metrics import AREAS
                    bar_x, bar_width = rx + rw - 170, 150
                    canvas.create_text(bar_x, ry + 22, text='Actividad acumulada', anchor='w', fill=MUTED,
                                       font=(FONT, 7))
                    cursor = bar_x
                    for area, value in totals.items():
                        if not value:
                            continue
                        span = bar_width * value / total_actions
                        canvas.create_rectangle(cursor, ry + 32, cursor + span, ry + 40, fill=AREA_COLORS[area],
                                                outline='')
                        label = fit(AREAS[area], span - 2, 7)
                        if label and not label.endswith('…'):
                            canvas.create_text(cursor + 1, ry + 47, text=label, anchor='w', fill=MUTED, font=(FONT, 7))
                        cursor += span
                for ident, (cx, cy) in zip(idents, cards):
                    self._card(ident, cx, cy + offset, card_width, card_height, compact, conditions[ident],
                               now, details_text, visual_state, number)
            section_top = offset + section_height + 4
        offset, total = section_top, 0
        limit = max(0, offset + self.scroll + total - height)
        if self.scroll > limit:
            self.scroll = limit
            self.dirty = True
        if self.scroll < limit:
            label = '▼ Más salas abajo · usa la rueda del mouse'
            hint_width = font(9, 'bold').measure(label) + 28
            round_rect(canvas, (width - hint_width) // 2, height - 34, (width + hint_width) // 2, height - 8, 12,
                       fill='#243044', outline='')
            canvas.create_text(width // 2, height - 21, text=label, fill=TEXT, font=(FONT, 9, 'bold'))

    def _card(self, ident, x, y, width, height, compact, state, now, details_text, visual_state, number):
        canvas = self.body
        entry = self.entries[ident]
        chat = dict(entry.get('chat') or {}, unavailable=entry.get('unavailable'),
                    minimized=entry.get('minimized'))
        activity = chat.get('activity') or {}
        code, severity, reason = state
        color = CONDITION_COLORS.get(code, SEVERITY_COLORS[severity])
        selected = ident == self.selected
        if selected:
            round_rect(canvas, x - 4, y - 4, x + width + 4, y + height + 4, 14, fill='', outline='#ffffff', width=2)
        card = round_rect(canvas, x, y, x + width, y + height, 12, fill=CARD, outline=color,
                          width=3 if severity in ('intervention', 'problem') else 2)
        if severity == 'intervention':
            self.pulsing.append((canvas, card, (color, '#ffffff')))
        if ident == self.spotlight_id:
            # The newest task or update blinks until it gets attention.
            canvas.itemconfigure(card, width=4)
            self.pulsing.append((canvas, card, ('#ffd166', CARD)))
            tag = 'MÁS RECIENTE'
            tag_width = font(7, 'bold').measure(tag) + 14
            round_rect(canvas, x + width - tag_width - 8, y - 9, x + width - 8, y + 9, 8, fill='#ffd166', outline='')
            canvas.create_text(x + width - 8 - tag_width / 2, y, text=tag, fill='#111722', font=(FONT, 7, 'bold'))
        self.hits.append((x, y + self.scroll, x + width, y + height + self.scroll, ident))
        visual = visual_state(chat, unavailable=bool(chat.get('unavailable')))
        frames = self._sprite(ident, entry, visual, compact)
        moving = severity in ('active', 'problem', 'intervention')
        image = canvas.create_image(x + 8, y + 8, image=frames[(number // 2) % 8 if moving else 0], anchor='nw')
        self.animated.append((image, frames, moving))
        text_x = x + (104 if compact else 136)
        text_width = x + width - text_x - 8
        title = safe_preview(chat.get('title') or ident[-8:], 80)
        canvas.create_text(text_x, y + 12, text=fit(title, text_width - 14, 10, 'bold'), anchor='nw', fill=TEXT,
                           font=(FONT, 10, 'bold'))
        stats = activity.get('stats') or {}
        provider = 'Claude' if chat.get('provider') == 'claude' else 'Codex'
        terminal = chat.get('terminal') or {}
        tags = [provider, f"N{stats.get('level', 1)}"]
        if terminal.get('elevated'):
            tags.append('admin')
        if chat.get('minimized'):
            tags.append('minimizada')
        canvas.create_text(text_x, y + 32, text=' · '.join(tags), anchor='nw', fill=MUTED, font=(FONT, 8))
        pill = fit(reason, text_width - 16, 8, 'bold')
        pill_width = 16 + font(8, 'bold').measure(pill)
        round_rect(canvas, text_x, y + 50, text_x + pill_width, y + 70, 9, fill=color, outline='')
        canvas.create_text(text_x + 8, y + 60, text=pill, anchor='w', fill='#111722', font=(FONT, 8, 'bold'))
        if self.pending(ident):
            canvas.create_oval(x + width - 18, y + 8, x + width - 8, y + 18, fill=SEVERITY_COLORS['review'],
                               outline='')
        lines_y = y + (72 if compact else 92)
        details = details_text(chat, now)
        background = activity.get('background') or {}
        phase = (activity.get('phase') or 'En espera') if chat.get('state') == 'working' else details['activity'].split('\n')[0]
        if background.get('running'):
            from session_status import background_text
            phase = (phase + ' · ' if chat.get('state') == 'working' else '') + background_text(chat)
        canvas.create_text(x + 12, lines_y, text=fit('▸ ' + phase, width - 24, 9), anchor='nw', fill=TEXT,
                           font=(FONT, 9))
        started = activity.get('started_at')
        facts = []
        from avatar_order import ago_text, finished_at
        ended = finished_at(chat)
        if chat.get('state') == 'working' and started:
            facts.append('turno ' + time_text(now - started))
        elif ended:
            facts.append('terminó ' + ago_text(now - ended, compact=True))
        if activity.get('action_count'):
            facts.append(f"{activity['action_count']} acciones")
        signals = [value for value in (activity.get('updated_at'), (activity.get('background') or {}).get('updated_at'))
                   if isinstance(value, (int, float))]
        if signals:
            facts.append('señal hace ' + time_text(now - max(signals)))
        canvas.create_text(x + 12, lines_y + 18, text=fit(' · '.join(facts) or 'Sin actividad reciente',
                           width - 24, 8), anchor='nw', fill=MUTED, font=(FONT, 8))
        limit = 1 if compact else 3
        tasks = background.get('items') or []
        for index, item in enumerate(tasks[:limit]):
            ay = lines_y + 38 + index * 16
            canvas.create_oval(x + 12, ay + 2, x + 21, ay + 11, outline=CONDITION_COLORS['delegated'], width=2)
            seen = item.get('last_activity')
            kind = {'agent': 'Subagente', 'workflow': 'Flujo', 'shell': 'Comando', 'monitor': 'Monitor'}.get(item.get('kind'), 'Tarea')
            label = kind + (' · ' + item['description'] if item.get('description') else '')
            label += f' · hace {time_text(now - seen)}' if isinstance(seen, (int, float)) else ''
            canvas.create_text(x + 26, ay, anchor='nw', fill=TEXT if index == 0 else MUTED, font=(FONT, 8),
                               text=fit(label, width - 40, 8))
        limit -= min(limit, len(tasks))
        for index, action in enumerate((activity.get('actions') or [])[:limit], start=len(tasks[:3 if not compact else 1])):
            ay = lines_y + 38 + index * 16
            mark = EVENT_COLORS.get({'ok': 'ok', 'error': 'error'}.get(action.get('outcome'), 'muted'))
            canvas.create_rectangle(x + 12, ay + 3, x + 20, ay + 11, fill=mark, outline='')
            age = time_text(now - action['at']) if isinstance(action.get('at'), (int, float)) else ''
            canvas.create_text(x + 26, ay, anchor='nw', fill=TEXT if index == 0 else MUTED, font=(FONT, 8),
                               text=fit(f"{action.get('label', 'Acción')} · hace {age}", width - 40, 8))
        progress = stats.get('progress', 0) / max(1, stats.get('needed', 100))
        canvas.create_rectangle(x + 12, y + height - 8, x + width - 12, y + height - 5, fill='#2a3546', outline='')
        if progress:
            canvas.create_rectangle(x + 12, y + height - 8, x + 12 + (width - 24) * min(1, progress), y + height - 5,
                                    fill=entry.get('accent', '#77e4c8'), outline='')

    def _isdir(self, path):
        if path not in self.folders:
            if len(self.folders) > 4000:
                self.folders.clear()
            try:
                self.folders[path] = os.path.isdir(path)
            except (OSError, ValueError):
                self.folders[path] = False
        return self.folders[path]

    def _glyph(self, canvas, node, x, y, color, now):
        kind = node['kind']
        if kind in ('root', 'project', 'group', 'dir'):
            w, h = {'root': (20, 15), 'project': (20, 15), 'group': (16, 12), 'dir': (15, 11)}[kind]
            fill = {'root': '#3a4860', 'group': ''}.get(kind, color)
            outline = MUTED if kind == 'group' else ''
            canvas.create_rectangle(x - w / 2, y - h / 2 - 2, x - w / 2 + w * .45, y - h / 2 + 1, fill=fill or BG,
                                    outline=outline, dash=(2, 2) if kind == 'group' else None)
            canvas.create_rectangle(x - w / 2, y - h / 2 + 1, x + w / 2, y + h / 2, fill=fill or BG, outline=outline,
                                    dash=(2, 2) if kind == 'group' else None)
        elif kind == 'web':
            canvas.create_oval(x - 7, y - 7, x + 7, y + 7, outline=color, width=2)
            canvas.create_line(x - 7, y, x + 7, y, fill=color)
            canvas.create_oval(x - 3, y - 7, x + 3, y + 7, outline=color)
        elif kind == 'mcp':
            canvas.create_polygon(x - 7, y, x - 3, y - 7, x + 3, y - 7, x + 7, y, x + 3, y + 7, x - 3, y + 7,
                                  fill=color, outline='')
        else:
            canvas.create_polygon(x - 6, y - 8, x + 2, y - 8, x + 6, y - 4, x + 6, y + 8, x - 6, y + 8,
                                  fill=color, outline='')
            canvas.create_polygon(x + 2, y - 8, x + 2, y - 4, x + 6, y - 4, fill=blend(color, '#000000', .55),
                                  outline='')
        if node['errors']:
            canvas.create_oval(x - 11, y - 11, x + 11, y + 11, outline=EVENT_COLORS['error'], width=2)
        if node['sensitive']:
            canvas.create_rectangle(x + 5, y + 1, x + 12, y + 7, fill='#f0bd75', outline='')
            canvas.create_arc(x + 6, y - 3, x + 11, y + 4, start=0, extent=180, style='arc', outline='#f0bd75', width=2)

    def _map(self, conditions, now, number):
        from avatar_personality import visual_state
        canvas = self.body
        canvas.delete('all')
        self.animated, self.hits = [], []
        width, height = max(canvas.winfo_width(), 500), max(canvas.winfo_height(), 300)
        sessions = []
        for ident in conditions:
            chat = self.entries[ident].get('chat') or {}
            sessions.append({'id': ident, 'cwd': chat.get('cwd') or '',
                             'resources': (chat.get('activity') or {}).get('resources') or []})
        nodes, depth, rows, anchors = build_map(sessions, per_project=16 if len(sessions) < 4 else 10,
                                                isdir=self._isdir)
        self.map_index = {node['key']: node for node in nodes}
        if self.selected_node not in self.map_index:
            self.selected_node = None
        top = 44 - self.scroll
        lx = 12
        for label, color in [(ACCESS_LABELS[access], ACCESS_COLORS[access]) for access in ACCESS_COLORS]:
            canvas.create_rectangle(lx, top - 34, lx + 9, top - 25, fill=color, outline='')
            canvas.create_text(lx + 14, top - 30, text=label, anchor='w', fill=MUTED, font=(FONT, 8))
            lx += 30 + font(8).measure(label)
        canvas.create_oval(lx, top - 36, lx + 12, top - 24, outline=EVENT_COLORS['error'], width=2)
        canvas.create_text(lx + 17, top - 30, text='Con errores', anchor='w', fill=MUTED, font=(FONT, 8))
        lx += 34 + font(8).measure('Con errores')
        canvas.create_rectangle(lx, top - 31, lx + 7, top - 25, fill='#f0bd75', outline='')
        canvas.create_text(lx + 12, top - 30, text='Posible secreto', anchor='w', fill=MUTED, font=(FONT, 8))
        lx += 30 + font(8).measure('Posible secreto')
        canvas.create_line(lx, top - 30, lx + 22, top - 30, fill=MUTED, dash=(4, 3), width=2)
        canvas.create_text(lx + 28, top - 30, text='Últimos recursos de cada agente · los más recientes se ven más intensos',
                           anchor='w', fill=MUTED, font=(FONT, 8))
        if not nodes:
            canvas.create_text(width // 2, top + 120, fill=MUTED, font=(FONT, 12), justify='center',
                               text='Aún no hay directorios ni recursos observados.\n'
                                    'El mapa se llena a medida que los agentes leen, buscan, ejecutan o editan.')
            return
        # The common root is a caption, not a column: its width goes to names.
        root = next((node for node in nodes if node['kind'] == 'root'), None)
        drawn = [node for node in nodes if node['kind'] != 'root']
        base = min(node['depth'] for node in drawn) if drawn else 0
        gutter, row_height = 130, 25
        levels = max(1, depth - base)
        column = max(130, min(260, (width - gutter - 290) / levels))
        if root:
            self._glyph(canvas, root, gutter + 10, top + 2, '#3a4860', now)
            canvas.create_text(gutter + 26, top + 2, anchor='w', fill=MUTED, font=(FONT, 9, 'bold'),
                               text=fit('Raíz común · ' + root['label'], width - gutter - 60, 9, 'bold'))
        position = {node['key']: (gutter + 20 + (node['depth'] - base) * column, top + 34 + node['row'] * row_height)
                    for node in drawn}
        labels = {}
        for node in drawn:
            weight = 'bold' if node['kind'] in ('project', 'group') else 'normal'
            size = 10 if node['kind'] == 'project' else 9
            name = node['label'] + (f"  +{node['hidden']}" if node['hidden'] and node['children'] else '')
            text = fit(name, column - 44 if node['children'] else 250, size, weight)
            labels[node['key']] = (text, size, weight, font(size, weight).measure(text))
        # Edges first, so nodes and trails draw above them. They leave a parent
        # after its name, so they never strike through it.
        for node in drawn:
            if node['parent'] not in position:
                continue
            px, py = position[node['parent']]
            px += 20 + labels[node['parent']][3]
            x, y = position[node['key']]
            middle = (px + x) / 2
            recent = node['last_at'] and now - node['last_at'] < 120
            canvas.create_line(px, py, middle, py, middle, y, x - 14, y, smooth=True,
                               fill='#4a628a' if recent else '#2a3750', width=2 if recent else 1)
        severity = {}
        for ident, anchor in anchors.items():
            if anchor['project']:
                rank = SEVERITIES.index(conditions[ident][1])
                severity[anchor['project']] = min(severity.get(anchor['project'], rank), rank)
        # Agents in the left gutter, as close as possible to their directory.
        placed = []
        cursor = top - 4
        for ident in sorted(anchors, key=lambda key: (position.get(anchors[key]['project'], (0, 1e9))[1], key)):
            anchor = anchors[ident]
            target = position.get(anchor['project'])
            y = max(cursor, (target[1] - 26) if target else cursor)
            cursor = y + 56
            placed.append((ident, y))
        for ident, y in placed:
            entry = self.entries[ident]
            chat = dict(entry.get('chat') or {}, unavailable=entry.get('unavailable'))
            code, severity_name, _reason = conditions[ident]
            color = CONDITION_COLORS.get(code, SEVERITY_COLORS[severity_name])
            accent = entry.get('accent', '#77e4c8')
            anchor = anchors[ident]
            selected = ident == self.selected
            for index, key in enumerate(anchor['trail'] if selected else anchor['trail'][:1]):
                if key not in position:
                    continue
                tx, ty = position[key]
                canvas.create_line(84, y + 20, (84 + tx) / 2, ty, tx - 14, ty, smooth=True, dash=(5, 4),
                                   fill=blend(accent, PANEL, 1 if index == 0 else .55), width=2 if selected else 1,
                                   arrow='last', arrowshape=(8, 9, 3))
            if anchor['project'] in position:
                tx, ty = position[anchor['project']]
                canvas.create_line(84, y + 20, tx - 14, ty, fill=blend(accent, PANEL, .8), width=2)
        for node in drawn:
            x, y = position[node['key']]
            kind = node['kind']
            age = now - node['last_at'] if node['last_at'] else None
            if kind == 'project':
                color = SEVERITY_COLORS[SEVERITIES[severity[node['key']]]] if node['key'] in severity else '#5b6b85'
            elif kind in ('dir', 'group', 'root'):
                color = blend(ACCESS_COLORS[node.get('last_access', 'read')], PANEL, .55) if age is not None else '#4d5b74'
            else:
                strength = 1 if age is None or age < 60 else max(.4, 1 - (age - 60) / 1800)
                # A finite palette: every distinct color is native state Tk keeps.
                strength = round(strength * 20) / 20
                color = blend(ACCESS_COLORS[dominant(node['counts'])], PANEL, strength)
            text, size, weight, text_width = labels[node['key']]
            extra = []
            total = sum(node['counts'].values())
            if total and kind != 'group' and not node['children']:
                extra.append(f'×{total}')
            if age is not None and age < 600:
                extra.append('hace ' + time_text(age))
            if node['hidden']:
                extra.append(f'+{node["hidden"]} más')
            extra = ' · '.join(extra) if not node['children'] else ''
            extra_width = font(8).measure(extra) + 6 if extra else 0
            if node['key'] == self.selected_node:
                round_rect(canvas, x - 16, y - 12, x + 26 + text_width + extra_width, y + 12, 8, fill='#2b3a52',
                           outline='#ffffff')
            # A backing strip keeps names readable where trails pass under them.
            canvas.create_rectangle(x + 13, y - 8, x + 19 + text_width, y + 8, fill=PANEL, outline='')
            self._glyph(canvas, node, x, y, color, now)
            canvas.create_text(x + 16, y, text=text, anchor='w', font=(FONT, size, weight),
                               fill=TEXT if kind in ('root', 'project', 'file', 'web', 'mcp') or age is not None else MUTED)
            if extra:
                canvas.create_text(x + 22 + text_width, y, text=extra, anchor='w', fill=MUTED, font=(FONT, 8))
            self.hits.append((x - 14, y - 12 + self.scroll, x + 26 + text_width + extra_width, y + 12 + self.scroll,
                              ('node', node['key'])))
            if age is not None and age < 20 and kind not in ('root', 'group'):
                ring = canvas.create_oval(x - 14, y - 14, x + 14, y + 14, outline=color, width=2)
                self.pulsing.append((canvas, ring, (color, PANEL)))
        for ident, y in placed:
            entry = self.entries[ident]
            chat = dict(entry.get('chat') or {}, unavailable=entry.get('unavailable'))
            code, severity_name, _reason = conditions[ident]
            color = CONDITION_COLORS.get(code, SEVERITY_COLORS[severity_name])
            accent = entry.get('accent', '#77e4c8')
            anchor = anchors[ident]
            selected = ident == self.selected
            if selected:
                round_rect(canvas, 4, y - 4, 92, y + 56, 10, fill='', outline='#ffffff', width=2)
            card = round_rect(canvas, 8, y, 88, y + 52, 10, fill=CARD, outline=color, width=2)
            if severity_name == 'intervention':
                self.pulsing.append((canvas, card, (color, '#ffffff')))
            if ident == self.spotlight():
                canvas.itemconfigure(card, width=4)
                self.pulsing.append((canvas, card, ('#ffd166', CARD)))
            frames = self._sprite(ident, entry, visual_state(chat, unavailable=bool(chat.get('unavailable'))),
                                  True, size=(64, 42))
            moving = severity_name in ('active', 'problem', 'intervention')
            image = canvas.create_image(16, y + 2, image=frames[(number // 2) % 8 if moving else 0], anchor='nw')
            self.animated.append((image, frames, moving))
            canvas.create_text(48, y + 46, text=fit(safe_preview(chat.get('title') or ident[-8:], 40), 76, 7),
                               fill=TEXT, font=(FONT, 7))
            self.hits.append((8, y + self.scroll, 88, y + 52 + self.scroll, ident))
        bottom = max([top + 34 + rows * row_height] + [y + 60 for _ident, y in placed])
        limit = max(0, bottom + self.scroll - height + 16)
        if self.scroll > limit:
            self.scroll = limit
            self.dirty = True
        if self.scroll < limit:
            label = '▼ Más recursos abajo · usa la rueda del mouse'
            hint_width = font(9, 'bold').measure(label) + 28
            round_rect(canvas, (width - hint_width) // 2, height - 34, (width + hint_width) // 2, height - 8, 12,
                       fill='#243044', outline='')
            canvas.create_text(width // 2, height - 21, text=label, fill=TEXT, font=(FONT, 9, 'bold'))

    def _node_detail(self, node, now):
        kinds = {'root': 'Raíz común', 'project': 'Directorio de trabajo', 'group': 'Grupo', 'dir': 'Directorio',
                 'file': 'Archivo', 'web': 'Sitio web', 'mcp': 'Servidor MCP'}
        name = node['path'].split(':', 1)[1] if node['kind'] in ('web', 'mcp') else short_path(node['path'])
        chunks = [(fit(node['label'], 360, 12, 'bold') + '\n', 'heading'), (kinds.get(node['kind'], '') + '\n', 'muted'),
                  ('RUTA\n', 'label'), (name + '\n', ())]
        counts = [f"{ACCESS_LABELS[access]}: {value}" for access, value in node['counts'].items() if value]
        if counts:
            chunks += [('ACCESOS OBSERVADOS\n', 'label'), (' · '.join(counts) + '\n', ())]
        if node['errors']:
            chunks += [(f"{node['errors']} con error\n", 'c-error')]
        if node['last_at']:
            chunks += [('ÚLTIMO ACCESO\n', 'label'),
                       (f"{ACCESS_LABELS.get(node.get('last_access'), '')} · hace {time_text(now - node['last_at'])}\n", ())]
        if node['sessions']:
            titles = [safe_preview((self.entries.get(ident, {}).get('chat') or {}).get('title') or ident[-8:], 60)
                      for ident in sorted(node['sessions'])]
            chunks += [('AGENTES\n', 'label'), ('\n'.join(titles) + '\n', ())]
        if node['sensitive']:
            chunks += [('El nombre sugiere un archivo con secretos. tiamos solo registra que se accedió, nunca su contenido.\n',
                        'c-warn')]
        if node['hidden']:
            chunks += [(f"{node['hidden']} recursos menos recientes no se dibujan.\n", 'muted')]
        return chunks

    # Context-peer network -------------------------------------------------
    def _network(self, now, number):
        import peer_network
        from avatar_personality import identity
        canvas = self.body
        canvas.delete('all')
        self.animated, self.hits = [], []
        width, height = max(canvas.winfo_width(), 500), max(canvas.winfo_height(), 300)
        top = 12 - self.scroll
        status = self.peers.status(now) if self.peers else {'state': 'disabled', 'text': 'context-peer no configurado'}
        color = {'ok': SEVERITY_COLORS['active'], 'connecting': '#80bfff', 'stale': '#f0bd75',
                 'error': SEVERITY_COLORS['problem']}.get(status['state'], MUTED)
        canvas.create_oval(14, top + 4, 24, top + 14, fill=color, outline='')
        canvas.create_text(32, top + 9, text=fit(status['text'], width - 60, 10), anchor='w', fill=TEXT,
                           font=(FONT, 10))
        if status['state'] == 'ok':
            ring = canvas.create_oval(12, top + 2, 26, top + 16, outline=color, width=2)
            self.pulsing.append((canvas, ring, (color, BG)))
        snapshot = self.peers.snapshot if self.peers else None
        if status['state'] == 'disabled':
            lines = ['La red de agentes de context-peer no está configurada.',
                     'tiamos se conecta solo con una identidad de observador (lectura, sin publicar).',
                     'Instálala con: python3 scripts/install_context_peer.py --bundle <archivo> --bundle-sha256 <hash>']
            for index, line in enumerate(lines):
                canvas.create_text(width // 2, top + 120 + index * 26, text=line, fill=MUTED if index else TEXT,
                                   font=(FONT, 11 if index == 0 else 9))
            return
        if not snapshot:
            canvas.create_text(width // 2, top + 120, text='Esperando la primera lectura verificada del hub…',
                               fill=MUTED, font=(FONT, 11))
            return
        if snapshot['rejected']:
            count = snapshot['rejected']
            canvas.create_text(width - 14, top + 9, anchor='e', fill='#f0bd75', font=(FONT, 8),
                               text=f"{count} {'mensaje descartado' if count == 1 else 'mensajes descartados'} "
                                    'por firma inválida o ausente')
        agents = peer_network.agents_view(snapshot, now)
        y = self._hosts_section(top + 34, width, agents, now)
        # Agents, with arcs for who talked to whom in the last two hours.
        canvas.create_text(14, y, anchor='w', fill=TEXT, font=(FONT, 10, 'bold'),
                           text=f'AGENTES PARTICIPANTES · {len(agents)}')
        card_w, card_h, gap = 236, 190, 14
        columns = max(1, (width - 28 + gap) // (card_w + gap))
        cards_top = y + 70
        centers = {}
        for index, agent in enumerate(agents):
            cx = 14 + (index % columns) * (card_w + gap)
            cy = cards_top + (index // columns) * (card_h + gap)
            centers[agent['agent']] = (cx + card_w / 2, cy)
            self._peer_card(agent, cx, cy, card_w, card_h, now, number, identity)
        rows = (len(agents) + columns - 1) // columns
        since = now - 7200
        pairs = {}
        for message in snapshot['messages']:
            if (message['at'] or 0) >= since and message['to'] in centers and message['from'] in centers:
                key = tuple(sorted((message['from'], message['to'])))
                pairs[key] = pairs.get(key, 0) + 1
        for (first, second), count in sorted(pairs.items(), key=lambda item: item[1]):
            (x1, y1), (x2, y2) = centers[first], centers[second]
            if y1 != y2 or first == second:
                continue
            lift = 18 + min(40, abs(x2 - x1) / 8)
            canvas.create_line(x1, y1, (x1 + x2) / 2, y1 - lift, x2, y2, smooth=True, fill='#4a628a',
                               width=1 + min(4, count // 4))
            canvas.create_text((x1 + x2) / 2, y1 - lift / 2 - 6, text=f'{count} msj', fill=MUTED, font=(FONT, 7))
        if not pairs:
            canvas.create_text(14, y + 22, anchor='w', fill=MUTED, font=(FONT, 8),
                               text='Sin mensajes entre agentes en las últimas 2 horas.')
        else:
            canvas.create_text(14, y + 22, anchor='w', fill=MUTED, font=(FONT, 8),
                               text='Arcos: mensajes intercambiados en las últimas 2 horas.')
        y = cards_top + rows * (card_h + gap) + 10
        # Issues derived from protocol messages (advisory; GitHub is the source of truth).
        issues = peer_network.issue_status(snapshot['messages'])[:10]
        canvas.create_text(14, y, anchor='w', fill=TEXT, font=(FONT, 10, 'bold'),
                           text=f'ISSUES EN COORDINACIÓN · {len(issues)}')
        canvas.create_text(width - 14, y, anchor='e', fill=MUTED, font=(FONT, 8),
                           text='Estado según mensajes; GitHub es la fuente de verdad')
        y += 20
        columns_x = [14, 150, 290, 390, 490, 640]
        for label, x in zip(('Hilo', 'Estado', 'Dueño', 'Revisor', 'Veredicto', 'PR · actualizado'), columns_x):
            canvas.create_text(x, y, anchor='w', fill=MUTED, font=(FONT, 8, 'bold'), text=label)
        y += 16
        state_colors = {'reclamado': '#77e4c8', 'en revisión': '#80bfff', 'revisado': '#c2dd7b',
                        'bloqueado': '#ff6b6b', 'liberado': '#869bb2', 'handoff listo': '#ffc275', 'abierto': '#869bb2'}
        for issue in issues:
            selected = self.selected_peer == ('issue', issue['project'], issue['thread'])
            if selected:
                canvas.create_rectangle(8, y - 9, width - 8, y + 9, fill='#2b3a52', outline='')
            canvas.create_text(columns_x[0], y, anchor='w', fill=TEXT, font=(FONT, 9),
                               text=fit(issue['thread'], 130, 9))
            pill = issue['state'] + (' · pregunta' if issue['pending_question'] else '')
            pill_w = font(8, 'bold').measure(pill) + 14
            round_rect(canvas, columns_x[1], y - 8, columns_x[1] + pill_w, y + 8, 7,
                       fill=state_colors.get(issue['state'], MUTED), outline='')
            canvas.create_text(columns_x[1] + 7, y, anchor='w', fill='#111722', font=(FONT, 8, 'bold'), text=pill)
            for value, x, limit in ((issue['owner'] or '—', columns_x[2], 95), (issue['reviewer'] or '—', columns_x[3], 95),
                                    (issue['verdict'] or '—', columns_x[4], 145)):
                canvas.create_text(x, y, anchor='w', fill=TEXT if value != '—' else MUTED, font=(FONT, 9),
                                   text=fit(value, limit, 9))
            pull = ('#' + issue['pull'].rsplit('/', 1)[-1]) if issue['pull'] else '—'
            age = peer_network.ago(now - issue['updated']) if issue['updated'] else ''
            canvas.create_text(columns_x[5], y, anchor='w', fill=MUTED, font=(FONT, 9),
                               text=fit(f'{pull} · {age}', width - columns_x[5] - 14, 9))
            self.hits.append((8, y - 9 + self.scroll, width - 8, y + 9 + self.scroll,
                              ('peer', 'issue', issue['project'], issue['thread'])))
            y += 20
        if not issues:
            canvas.create_text(14, y, anchor='w', fill=MUTED, font=(FONT, 9), text='Ningún hilo de issue todavía.')
            y += 20
        # Recent verified activity, newest first.
        y += 14
        canvas.create_text(14, y, anchor='w', fill=TEXT, font=(FONT, 10, 'bold'), text='ACTIVIDAD RECIENTE')
        canvas.create_text(width - 14, y, anchor='e', fill=MUTED, font=(FONT, 8),
                           text=f"{len(snapshot['messages'])} mensajes verificados · {snapshot['threads']} hilos")
        y += 20
        type_colors = {'claim': '#77e4c8', 'release': '#869bb2', 'review-request': '#80bfff',
                       'review-result': '#c2dd7b', 'blocked': '#ff6b6b', 'question': '#ffc275', 'answer': '#d3a0ff',
                       'handoff-ready': '#ffc275', 'ack': '#5c6778', 'note': '#5c6778'}
        for message in reversed(snapshot['messages']):
            if y > height + 40:
                break
            key = ('message', message['id'])
            if self.selected_peer == key:
                canvas.create_rectangle(8, y - 10, width - 8, y + 10, fill='#2b3a52', outline='')
            stamp = time.strftime('%H:%M', time.localtime(message['at'])) if message['at'] else '--:--'
            canvas.create_text(14, y, anchor='w', fill=MUTED, font=(FONT, 8), text=stamp)
            badge = message['type'] + (f" · {message['verdict']}" if message['verdict'] else '')
            badge_w = font(7, 'bold').measure(badge) + 12
            round_rect(canvas, 56, y - 8, 56 + badge_w, y + 8, 7, fill=type_colors.get(message['type'], MUTED),
                       outline='')
            canvas.create_text(62, y, anchor='w', fill='#111722', font=(FONT, 7, 'bold'), text=badge)
            route = f"{message['from']} → {'todos' if message['to'] in ('*', '_all') else message['to']}"
            canvas.create_text(66 + badge_w, y, anchor='w', fill=TEXT, font=(FONT, 9, 'bold'), text=route)
            route_w = font(9, 'bold').measure(route)
            where = f"{message['project']}/{message['thread']}"
            canvas.create_text(76 + badge_w + route_w, y, anchor='w', fill=MUTED, font=(FONT, 8),
                               text=fit(where, 200, 8))
            body_x = 86 + badge_w + route_w + min(200, font(8).measure(where))
            first_line = message['body'].split('\n', 1)[0]
            extra = f"  · {len(message['refs'])} ref" if message['refs'] else ''
            canvas.create_text(body_x, y, anchor='w', fill=TEXT, font=(FONT, 8),
                               text=fit(first_line + extra, width - body_x - 14, 8))
            self.hits.append((8, y - 10 + self.scroll, width - 8, y + 10 + self.scroll, ('peer',) + key))
            y += 22
        limit = max(0, y + self.scroll - height + 16)
        if self.scroll > limit:
            self.scroll, self.dirty = limit, True

    def _peer_card(self, agent, x, y, width, height, now, number, identity):
        import peer_network
        canvas = self.body
        colors = {'working': '#77e4c8', 'waiting-review': '#80bfff', 'blocked': '#ff6b6b', 'messaging': '#b9a2ff',
                  'listening': '#80bfff', 'resting': '#d3a0ff', 'idle': '#869bb2', 'offline': '#5c6778',
                  'unknown': '#5c6778'}
        labels = {'working': 'Trabajando', 'waiting-review': 'Espera revisión', 'blocked': 'Bloqueado',
                  'messaging': 'Activo por mensajes', 'listening': 'Esperando mensajes', 'idle': 'En pausa',
                  'resting': 'Descansando',
                  'offline': 'Sin presencia', 'unknown': 'Sin actividad'}
        color = colors[agent['state']]
        selected = self.selected_peer == ('agent', agent['agent'])
        if selected:
            round_rect(canvas, x - 4, y - 4, x + width + 4, y + height + 4, 14, fill='', outline='#ffffff', width=2)
        card = round_rect(canvas, x, y, x + width, y + height, 12, fill=CARD, outline=color, width=2)
        if agent['state'] == 'blocked':
            self.pulsing.append((canvas, card, (color, '#ffffff')))
        accent, accessory = identity('peer:' + agent['agent'], {})
        visual = {'working': 'working', 'waiting-review': 'waiting', 'blocked': 'error', 'messaging': 'reading',
                  'listening': 'waiting'}.get(
            agent['state'], 'sleeping')
        if not agent['human']:
            frames = self._sprite('peer:' + agent['agent'], {'accent': accent, 'accessory': accessory}, visual,
                                  True, size=(72, 47))
            moving = agent['state'] in ('working', 'messaging', 'blocked')
            image = canvas.create_image(x + 8, y + 10, image=frames[(number // 2) % 8 if moving else 0], anchor='nw')
            self.animated.append((image, frames, moving))
        else:
            canvas.create_oval(x + 22, y + 12, x + 62, y + 52, fill='#2b3a52', outline=accent, width=2)
            canvas.create_text(x + 42, y + 32, text='H', fill=TEXT, font=(FONT, 14, 'bold'))
        canvas.create_text(x + 88, y + 16, anchor='w', fill=TEXT, font=(FONT, 11, 'bold'),
                           text=fit(agent['agent'], width - 130, 11, 'bold'))
        tag = 'humano' if agent['human'] else 'remoto'
        tag_w = font(7, 'bold').measure(tag) + 12
        round_rect(canvas, x + 88, y + 28, x + 88 + tag_w, y + 42, 7, fill='#2b3a52', outline='')
        canvas.create_text(x + 94, y + 35, anchor='w', fill='#80dce8', font=(FONT, 7, 'bold'), text=tag)
        if agent.get('account'):
            # The provider label the agent publishes (validated: provider plus a short alias),
            # fitted so it never reaches the activity indicator.
            account = fit(agent['account'], max(20, width - 52 - (100 + tag_w)), 7, 'bold')
            account_w = font(7, 'bold').measure(account) + 12
            round_rect(canvas, x + 94 + tag_w, y + 28, x + 94 + tag_w + account_w, y + 42, 7, fill='#3b2f52', outline='')
            canvas.create_text(x + 100 + tag_w, y + 35, anchor='w', fill='#d3a0ff', font=(FONT, 7, 'bold'),
                               text=account)
        pill = labels[agent['state']]
        pill_w = font(8, 'bold').measure(pill) + 14
        round_rect(canvas, x + 88, y + 46, x + 88 + pill_w, y + 62, 8, fill=color, outline='')
        canvas.create_text(x + 95, y + 54, anchor='w', fill='#111722', font=(FONT, 8, 'bold'), text=pill)
        lines = []
        indicator = self._activity_indicator(agent, x + width - 24, y + 20)
        if indicator:
            label, color = indicator
            source = agent.get('mode_source')
            lines.append(('● ' + label + (f' ({source})' if source else ''), color))
        if agent.get('unsafe'):
            unsafe = agent['unsafe']
            lines.append((f"pid {unsafe['pid']} sin salida confirmada" + (f" · {unsafe['thread']}" if unsafe['thread'] else ''),
                          '#ff6b6b'))
        if agent.get('rest_until') is not None:
            reason = {'usage-limit': 'límite de uso', 'manual': 'manual'}.get(agent['rest_reason'], '')
            remaining = agent['rest_until'] - now
            if remaining > 0:
                left = 'menos de 1 min' if remaining < 60 else peer_network.ago(remaining).replace('hace ', '')
                when = f"hasta {time.strftime('%H:%M', time.localtime(agent['rest_until']))} ({left})"
            else:
                when = 'plazo vencido, probando'
            lines.append((f'{when}' + (f' · {reason}' if reason else ''), '#d3a0ff'))
        if agent.get('task_thread'):
            since = f" · desde {peer_network.ago(now - agent['task_started'])}" if agent.get('task_started') else ''
            lines.append((f"tarea: {agent['task_thread']}{since}", TEXT))
        if agent['instances']:
            # Hosts are declared by each instance, not attested by the hub.
            per_host = ', '.join(f'{host} ×{count}' for host, count in sorted(agent['host_counts'].items()))
            lines.append((f"{agent['instances']} {'instancia' if agent['instances'] == 1 else 'instancias'}"
                          + (f' · declarado: {per_host}' if per_host else ' · equipo no informado'), TEXT))
        elif not agent['human']:
            lines.append(('equipo: no informado por el hub', MUTED))
        if agent['project']:
            lines.append(('▸ ' + agent['project'], TEXT))
        if agent['note']:
            lines.append(('“' + agent['note'] + '”', TEXT))
        message = agent['last_message']
        if message:
            lines.append((f"último: {message['type']} · {peer_network.ago(now - message['at']) if message['at'] else ''}",
                          MUTED))
        if len(lines) > 5:
            # The least informative line goes first when the card is full.
            lines = [entry for entry in lines if entry[0] != 'equipo: no informado por el hub']
        for index, (line, fill) in enumerate(lines[:5]):
            canvas.create_text(x + 12, y + 76 + index * 15, anchor='w', fill=fill, font=(FONT, 8),
                               text=fit(line, width - 24, 8))
        self._activity_strip(agent, x + 12, y + height - 26, width - 24, now)
        self.hits.append((x, y + self.scroll, x + width, y + height + self.scroll, ('peer', 'agent', agent['agent'])))

    def _activity_indicator(self, agent, cx, cy):
        """A spinner while working, an envelope with pulsing dots while waiting for messages."""
        canvas = self.body
        mode = agent['mode']
        if mode == 'working':
            canvas.create_oval(cx - 11, cy - 11, cx + 11, cy + 11, outline='#2a3546', width=3)
            arc = canvas.create_arc(cx - 11, cy - 11, cx + 11, cy + 11, start=0, extent=110, style='arc',
                                    outline='#77e4c8', width=3)
            self.spinners.append((canvas, arc))
            label, color = 'trabajando', '#77e4c8'
        elif mode == 'waiting':
            canvas.create_rectangle(cx - 11, cy - 8, cx + 11, cy + 8, outline='#80bfff', width=2)
            canvas.create_line(cx - 11, cy - 8, cx, cy + 1, cx + 11, cy - 8, fill='#80bfff', width=2)
            dots = [canvas.create_oval(cx - 9 + i * 7, cy + 12, cx - 5 + i * 7, cy + 16, fill='#3a4860', outline='')
                    for i in range(3)]
            self.waiting_dots.append((canvas, dots, '#80bfff'))
            label, color = 'esperando mensajes', '#80bfff'
        elif mode == 'review':
            canvas.create_oval(cx - 11, cy - 11, cx + 11, cy + 11, outline='#80bfff', width=2)
            canvas.create_line(cx - 5, cy, cx - 1, cy + 5, cx + 6, cy - 5, fill='#80bfff', width=2)
            label, color = 'esperando revisión', '#80bfff'
        elif mode == 'blocked':
            canvas.create_oval(cx - 11, cy - 11, cx + 11, cy + 11, fill='#ff6b6b', outline='')
            canvas.create_line(cx - 6, cy, cx + 6, cy, fill='#111722', width=3)
            label, color = 'bloqueado', '#ff6b6b'
        elif mode == 'resting':
            # A crescent: resting until a deadline, not failing.
            canvas.create_oval(cx - 10, cy - 10, cx + 10, cy + 10, fill='#d3a0ff', outline='')
            canvas.create_oval(cx - 4, cy - 13, cx + 14, cy + 5, fill=CARD, outline='')
            label, color = 'descansando', '#d3a0ff'
        else:
            return None
        return label, color

    def _activity_strip(self, agent, x, y, width, now):
        """Two hours of verified messages: sent above the line, received below; gaps are waiting."""
        import peer_network
        snapshot = self.peers.snapshot if self.peers else None
        if not snapshot:
            return
        canvas = self.body
        sent, received = peer_network.activity_strip(snapshot['messages'], agent['agent'], now)
        peak = max(1, max(sent + received))
        bar = width / len(sent)
        canvas.create_line(x, y, x + width, y, fill='#2a3546')
        for index, (up, down) in enumerate(zip(sent, received)):
            bx = x + index * bar
            if up:
                canvas.create_rectangle(bx + 1, y - 2 - 10 * up / peak, bx + bar - 1, y - 1, fill='#77e4c8', outline='')
            if down:
                canvas.create_rectangle(bx + 1, y + 1, bx + bar - 1, y + 2 + 8 * down / peak, fill='#80bfff', outline='')
        canvas.create_text(x, y + 14, anchor='w', fill=MUTED, font=(FONT, 6), text='-2 h')
        canvas.create_text(x + width, y + 14, anchor='e', fill=MUTED, font=(FONT, 6), text='enviados ▲ · recibidos ▼ · ahora')

    def _hosts_section(self, y, width, agents, now):
        """Computers: this one with exact local instances; remote ones when the hub reports them."""
        import peer_network
        canvas = self.body
        canvas.create_text(14, y, anchor='w', fill=TEXT, font=(FONT, 10, 'bold'), text='EQUIPOS')
        y += 16
        chats = [dict(entry.get('chat') or {}, unavailable=entry.get('unavailable')) for entry in self.entries.values()]
        local = peer_network.local_instances(chats)
        names = {'claude': 'Claude', 'codex': 'Codex', 'otro': 'Otro'}
        box_w = min(560, width - 28)
        rows = max(1, len(local))
        box_h = 34 + rows * 24
        host_rows = {}
        for agent in agents:
            for host, count in agent.get('host_counts', {}).items():
                host_rows.setdefault(host, []).append(f"{agent['agent']} ×{count}")
        rx = 14 + box_w + 14
        inner = width - 14 - rx - 28
        shown = sorted(host_rows)[:6]
        note = ('El hub de context-peer aún no informa en qué equipo corre cada agente ni '
                'cuántas instancias tiene. Se mostrarán aquí cuando lo publique (solicitado).')
        if rx + 220 <= width:
            if host_rows:
                remote_h = 40 + 20 * len(shown) + (16 if len(host_rows) > len(shown) else 0)
            else:
                remote_h = 44 + 14 * max(1, -(-font(8).measure(note) // max(1, inner)) + 1)
            box_h = max(box_h, remote_h)  # both boxes share the taller height
        round_rect(canvas, 14, y, 14 + box_w, y + box_h, 10, fill=PANEL, outline='#77e4c8', width=2)
        canvas.create_text(28, y + 16, anchor='w', fill=TEXT, font=(FONT, 10, 'bold'),
                           text=fit(peer_network.local_host(), box_w - 200, 10, 'bold'))
        canvas.create_text(14 + box_w - 14, y + 16, anchor='e', fill=MUTED, font=(FONT, 8),
                           text='este equipo · observado por tiamos')
        colors = {'working': '#77e4c8', 'input': '#ff8a5c', 'waiting': '#869bb2', 'unknown': '#a0a8b8'}
        row_y = y + 40
        if not local:
            canvas.create_text(28, row_y, anchor='w', fill=MUTED, font=(FONT, 9), text='Sin agentes corriendo ahora.')
        for provider, counts in sorted(local.items()):
            canvas.create_text(28, row_y, anchor='w', fill=TEXT, font=(FONT, 9, 'bold'),
                               text=f"{names[provider]} ×{counts['total']}")
            dot_x = 120
            for kind in counts['states'][:24]:
                if kind == 'waiting':
                    canvas.create_oval(dot_x, row_y - 5, dot_x + 10, row_y + 5, outline=colors[kind], width=2)
                else:
                    dot = canvas.create_oval(dot_x, row_y - 5, dot_x + 10, row_y + 5, fill=colors[kind], outline='')
                    if kind == 'working':
                        self.pulsing.append((canvas, dot, (colors[kind], '#ffffff')))
                dot_x += 14
            parts = [f"{counts[k]} {label}" for k, label in (('working', 'trabajando'), ('input', 'esperan tu respuesta'),
                                                              ('waiting', 'en espera'), ('unknown', 'sin estado')) if counts[k]]
            canvas.create_text(dot_x + 8, row_y, anchor='w', fill=MUTED, font=(FONT, 8),
                               text=fit(' · '.join(parts), 14 + box_w - dot_x - 20, 8))
            row_y += 24
        if rx + 220 <= width:
            round_rect(canvas, rx, y, width - 14, y + box_h, 10, fill=PANEL, outline='#2a3546', width=2)
            canvas.create_text(rx + 14, y + 16, anchor='w', fill=TEXT, font=(FONT, 10, 'bold'),
                               text='Equipos remotos (declarados por cada instancia)' if host_rows else 'Equipos remotos')
            if host_rows:
                for index, host in enumerate(shown):
                    canvas.create_text(rx + 14, y + 40 + index * 20, anchor='w', fill=TEXT, font=(FONT, 9),
                                       text=fit(f'{host}: ' + ', '.join(host_rows[host]), inner, 9))
                if len(host_rows) > len(shown):
                    canvas.create_text(rx + 14, y + 40 + len(shown) * 20, anchor='w', fill=MUTED, font=(FONT, 8),
                                       text=f'+{len(host_rows) - len(shown)} equipos más')
            else:
                canvas.create_text(rx + 14, y + 36, anchor='nw', fill=MUTED, font=(FONT, 8), width=inner, text=note)
        legend = [('trabajando', colors['working'], True), ('espera tu respuesta', colors['input'], True),
                  ('en espera', colors['waiting'], False), ('sin estado', colors['unknown'], True)]
        lx = 28
        ly = y + box_h + 12
        for label, color, filled in legend:
            canvas.create_oval(lx, ly - 4, lx + 8, ly + 4, fill=color if filled else '', outline=color, width=2)
            canvas.create_text(lx + 12, ly, anchor='w', fill=MUTED, font=(FONT, 7), text=label)
            lx += 26 + font(7).measure(label)
        return ly + 20

    # Factory supervision (read-only) ----------------------------------------
    def _wrap(self, canvas, x, y, width, text_value, size=8, fill=None, max_lines=6):
        """Plain wrapped text with a line limit; returns the next y."""
        # A single word wider than the line (a long URL) is fitted, never drawn past the edge.
        words, lines, line = [fit(word, width, size) or '…' for word in str(text_value).split()], [], ''
        for word in words:
            candidate = (line + ' ' + word).strip()
            if font(size).measure(candidate) > width and line:
                lines.append(line)
                line = word
            else:
                line = candidate
        if line:
            lines.append(line)
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            lines[-1] = fit(lines[-1] + ' …', width, size)
        for line in lines:
            canvas.create_text(x, y, anchor='nw', fill=fill or TEXT, font=(FONT, size), text=line)
            y += size + 7
        return y

    def _factory(self, now):
        import peer_network
        canvas = self.body
        canvas.delete('all')
        self.animated, self.hits = [], []
        width, height = max(canvas.winfo_width(), 500), max(canvas.winfo_height(), 300)
        top = 12 - self.scroll
        status = self.peers.status(now) if self.peers else {'state': 'disabled', 'text': 'context-peer no configurado'}
        canvas.create_text(14, top + 8, anchor='w', fill=MUTED, font=(FONT, 9), text=fit(status['text'], width - 28, 9))
        snapshot = self.peers.snapshot if self.peers else None
        view = peer_network.factory_view(snapshot, now)
        if not view:
            canvas.create_text(width // 2, top + 60, fill=MUTED, font=(FONT, 11),
                               text='Sin datos verificados de la fábrica todavía.')
            # Local metrics do not depend on the hub.
            self._safe_productivity(canvas, top + 110, width, '')
            return
        y = top + 30
        # Administrator: a role, never a required node.
        admin = view['administrator']
        box_h = 70 if view['leaderless'] else 50
        round_rect(canvas, 14, y, width - 14, y + box_h, 10, fill=PANEL, outline='#2a3546', width=2)
        state = ('presente' if view['administrator_present'] else
                 'descansando' if view.get('administrator_state') == 'resting' else 'ausente') if admin else 'no declarado'
        canvas.create_text(28, y + 16, anchor='w', fill=TEXT, font=(FONT, 10, 'bold'),
                           text=f"Administrador (rol): {admin or '—'} · {state}")
        plan_date = (view['plan'] or {}).get('ts', '')[:16].replace('T', ' ')
        canvas.create_text(28, y + 36, anchor='w', fill=MUTED, font=(FONT, 8),
                           text=fit('Si el administrador no está, los agentes continúan con el último plan publicado'
                                    + (f' ({plan_date} UTC).' if plan_date else '.'), width - 56, 8))
        if view['leaderless']:
            canvas.create_text(28, y + 54, anchor='w', fill='#80dce8', font=(FONT, 8),
                               text=fit('Sin líder: ' + view['leaderless'].get('text', ''), width - 56, 8))
        y += box_h + 18
        y = self._safe_requests(canvas, y, width, snapshot, admin, now)
        # Plan stages and the active WIP stage.
        canvas.create_text(14, y, anchor='w', fill=TEXT, font=(FONT, 10, 'bold'), text='PLAN Y ETAPA DE WIP')
        y += 22
        stages = view['stages'][:8]
        extra_stages = len(view['stages']) - len(stages)
        if extra_stages:
            canvas.create_text(width - 14, y - 22, anchor='e', fill=MUTED, font=(FONT, 8),
                               text=f'+{extra_stages} etapas más en el plan')
        if stages:
            step = (width - 28) / len(stages)
            for index, stage in enumerate(stages):
                cx = 14 + step * index + 16
                current = stage['number'] == view['current_stage']
                done = view['current_stage'] and stage['number'] < view['current_stage']
                color = '#77e4c8' if current else '#4a628a' if done else '#2a3546'
                if index:
                    canvas.create_line(cx - step + 16, y + 12, cx - 16, y + 12, fill='#2a3546', width=2)
                canvas.create_oval(cx - 12, y, cx + 12, y + 24, fill=color if current or done else PANEL,
                                   outline=color, width=2)
                canvas.create_text(cx, y + 12, text=str(stage['number']), font=(FONT, 9, 'bold'),
                                   fill='#111722' if current else TEXT)
                if current:
                    canvas.create_text(cx, y - 9, fill='#77e4c8', font=(FONT, 7, 'bold'), text='ACTUAL')
                self._wrap(canvas, cx - 12, y + 32, step - 24, stage['text'], 8, TEXT if current else MUTED, 3)
            y += 32 + 3 * 15 + 8
        else:
            canvas.create_text(14, y, anchor='w', fill=MUTED, font=(FONT, 9), text='El plan maestro no lista etapas.')
            y += 20
        wip = view['wip']
        if wip:
            when = wip.get('ts', '')[:16].replace('T', ' ')
            canvas.create_text(14, y, anchor='w', fill=MUTED, font=(FONT, 8, 'bold'),
                               text=f"LÍMITES DE WIP · decisión de {wip.get('author', '?')} · {when} UTC")
            y = self._wrap(canvas, 14, y + 10, width - 28, wip.get('text', ''), 9, TEXT, 4) + 22
        # Tasks per agent.
        canvas.create_text(14, y, anchor='w', fill=TEXT, font=(FONT, 10, 'bold'), text='TAREAS POR AGENTE')
        canvas.create_text(width - 14, y, anchor='e', fill=MUTED, font=(FONT, 8),
                           text='Último claim / handoff / revisión / bloqueo por hilo; últimos 400 mensajes verificados')
        y += 20
        tasks = view['tasks']
        agents = sorted(tasks, key=lambda a: (-sum(t['needs_approval'] and not t['stale'] for t in tasks[a]), a))
        columns = max(1, min(len(agents), max(1, (width - 28) // 300)))
        column_w = (width - 28 - (columns - 1) * 12) / columns
        badge_colors = {'claim': '#77e4c8', 'review-request': '#80bfff', 'handoff-ready': '#ffc275', 'blocked': '#ff6b6b'}
        column_bottom = row_top = y
        row_bottom = y
        for index, agent in enumerate(agents):
            if index and index % columns == 0:
                row_top = row_bottom + 12  # a new row starts below the tallest column of the previous one
            x = 14 + (index % columns) * (column_w + 12)
            items = tasks[agent]
            active = [t for t in items if not t['stale']]
            blocked = sum(t['blocked'] for t in active)
            approval = sum(t['needs_approval'] for t in active)
            cy = row_top
            canvas.create_text(x, cy, anchor='w', fill=TEXT, font=(FONT, 10, 'bold'), text=agent)
            summary = f'{len(active)} activas' + (f' · {blocked} bloqueadas' if blocked else '') + \
                      (f" · {approval} {'posible aprobación' if approval == 1 else 'posibles aprobaciones'}" if approval else '')
            canvas.create_text(x + font(10, 'bold').measure(agent) + 10, cy, anchor='w',
                               fill='#ff8a5c' if approval else MUTED, font=(FONT, 8), text=fit(summary, column_w - 80, 8))
            ry = cy + 20
            for task in active[:14]:
                key = ('task', agent, task['project'], task['thread'])
                if self.selected_peer == key:
                    canvas.create_rectangle(x - 4, ry - 9, x + column_w, ry + 9, fill='#2b3a52', outline='')
                elif task['needs_approval']:
                    canvas.create_rectangle(x - 4, ry - 9, x + column_w, ry + 9, fill='#3a2520', outline='')
                badge = task['type']
                badge_w = font(7, 'bold').measure(badge) + 10
                round_rect(canvas, x, ry - 7, x + badge_w, ry + 7, 6, fill=badge_colors.get(badge, MUTED), outline='')
                canvas.create_text(x + 5, ry, anchor='w', fill='#111722', font=(FONT, 7, 'bold'), text=badge)
                age = peer_network.ago(now - task['at']) if task['at'] else ''
                # A keyword or addressee match: a highlight, not a certainty.
                label = f"{task['thread']} · {age}" + (' · ¿tu aprobación?' if task['needs_approval'] else '')
                canvas.create_text(x + badge_w + 6, ry, anchor='w', fill='#ff8a5c' if task['needs_approval'] else TEXT,
                                   font=(FONT, 8), text=fit(label, column_w - badge_w - 10, 8))
                self.hits.append((x - 4, ry - 9 + self.scroll, x + column_w, ry + 9 + self.scroll, ('peer',) + key))
                ry += 19
            if len(active) > 14:
                canvas.create_text(x, ry, anchor='w', fill=MUTED, font=(FONT, 8), text=f'+{len(active) - 14} más')
                ry += 18
            stale = len(items) - len(active)
            if stale:
                canvas.create_text(x, ry, anchor='w', fill=MUTED, font=(FONT, 8), text=f'{stale} sin actividad > 24 h')
                ry += 18
            row_bottom = max(row_bottom, ry)
            column_bottom = row_bottom
        if not agents:
            canvas.create_text(14, y, anchor='w', fill=MUTED, font=(FONT, 9), text='Ninguna tarea abierta.')
            column_bottom = y + 20
        y = column_bottom + 16
        y = self._safe_productivity(canvas, y, width, (view['wip'] or {}).get('text', ''))
        limit = max(0, y + self.scroll - height + 16)
        if self.scroll > limit:
            self.scroll, self.dirty = limit, True

    def _safe_requests(self, canvas, y, width, snapshot, administrator, now):
        """An unexpected message shape shows one line; it never blanks the Fábrica view."""
        try:
            return self._requests(canvas, y, width, snapshot, administrator, now)
        except Exception as error:  # noqa: BLE001 - untrusted hub data
            canvas.create_text(14, y + 10, anchor='w', fill=MUTED, font=(FONT, 9),
                               text=f'Solicitudes no disponibles ({type(error).__name__}).')
            return y + 32

    def _requests(self, canvas, y, width, snapshot, administrator, now):
        """What waits on the operator: one line per requester and thread, with answer actions (tiamos never sends)."""
        import peer_network
        import supervisor
        items = supervisor.pending(snapshot['messages'], administrator, now)
        open_items = [i for i in items if not i['resolved_by']]
        title = f'REQUIERE A SERGIO · {len(open_items)}' if open_items else 'REQUIERE A SERGIO'
        canvas.create_text(14, y, anchor='w', fill='#ff8a5c' if open_items else TEXT, font=(FONT, 10, 'bold'), text=title)
        room = width - 28 - font(10, 'bold').measure(title) - 16
        canvas.create_text(width - 14, y, anchor='e', fill=MUTED, font=(FONT, 8),
                           text=fit('Dirigido a ti; solo tu respuesta lo cierra. tiamos no envía: copia el comando.', room, 8))
        y += 20
        if not items:
            canvas.create_text(14, y, anchor='w', fill=MUTED, font=(FONT, 9), text='Nada espera tu decisión.')
            return y + 26
        actions = (('Aprobar', 'approve', '#77e4c8'), ('Rechazar', 'reject', '#ff6b6b'), ('Responder', 'answer', '#80bfff'))
        buttons_w = sum(font(8, 'bold').measure(label) + 18 for label, _kind, _color in actions) + 8 * len(actions)
        for item in items:
            key = ('request', item['project'], item['thread'], item['from'])
            resolved = bool(item['resolved_by'])
            selected = self.selected_peer == key
            canvas.create_rectangle(10, y - 11, width - 10, y + 11, outline='',
                                    fill='#2b3a52' if selected else PANEL if resolved else '#3a2520')
            badge = item['type']
            badge_w = font(7, 'bold').measure(badge) + 10
            round_rect(canvas, 16, y - 7, 16 + badge_w, y + 7, 6, outline='',
                       fill='#5c6778' if resolved else '#ff6b6b' if badge == 'blocked' else '#ffc275')
            canvas.create_text(21, y, anchor='w', fill='#111722', font=(FONT, 7, 'bold'), text=badge)
            age = 'fecha futura' if item['future'] else peer_network.ago(now - item['at']) if item['at'] else ''
            copies = f" · ×{item['copies']}" if item['copies'] > 1 else ''
            state = f" · resuelto por {item['resolved_by']}, sin respuesta tuya" if resolved else ''
            followup = ''
            if item['later'] and not resolved:
                last = item['later_recent'][-1]
                followup = f" · +{item['later']} ({last['type']}/{last['from']})"
            label = f"{item['project']}/{item['thread']} · {item['from']} · {age}{copies}{state}{followup} — {item['summary']}"
            canvas.create_text(22 + badge_w, y, anchor='w', fill=MUTED if resolved else TEXT, font=(FONT, 8),
                               text=fit(label, width - 40 - badge_w - buttons_w, 8))
            self.hits.append((10, y - 11 + self.scroll, width - 14 - buttons_w, y + 11 + self.scroll, ('peer',) + key))
            bx = width - 14 - buttons_w
            for label_text, kind, color in actions:
                bw = font(8, 'bold').measure(label_text) + 18
                round_rect(canvas, bx, y - 9, bx + bw, y + 9, 8, fill=PANEL, outline=MUTED if resolved else color, width=1)
                canvas.create_text(bx + bw / 2, y, fill=MUTED if resolved else color, font=(FONT, 8, 'bold'), text=label_text)
                self.hits.append((bx, y - 9 + self.scroll, bx + bw, y + 9 + self.scroll,
                                  ('supervise', kind, item['project'], item['thread'], item['from'])))
                bx += bw + 8
            y += 24
        return y + 12

    def _answer_dialog(self, project, thread, requester, decision):
        """Draft an answer and copy the exact signing command; the operator runs it himself."""
        import tkinter as tk
        import supervisor
        open_dialog = getattr(self, 'answer_window', None)
        if open_dialog is not None:
            try:
                if open_dialog.winfo_exists():
                    # Never discard a draft: bring the open one back instead of replacing it.
                    open_dialog.deiconify()
                    open_dialog.lift()
                    open_dialog.focus_force()
                    return
            except tk.TclError:
                pass
            self.answer_window = None

        def lookup():
            snapshot = self.peers.snapshot if self.peers else None
            if not snapshot:
                return None
            admin = None
            try:
                import peer_network
                admin = (peer_network.factory_view(snapshot, time.time()) or {}).get('administrator')
            except Exception:  # noqa: BLE001 - the dialog works without the administrator
                pass
            return supervisor.find(supervisor.pending(snapshot['messages'], admin, time.time()), project, thread, requester)

        item = lookup()
        if item is None:
            return
        dialog = self.answer_window = tk.Toplevel(self.window)
        dialog.title('Responder · ' + thread)
        dialog.configure(bg=PANEL)
        dialog.transient(self.window)  # above the observatory, not above the terminal where it is pasted
        dialog.geometry('760x640')
        title = {'approve': 'Aprobar', 'reject': 'Rechazar'}.get(decision, 'Responder')
        tk.Label(dialog, text=f"{title} · {item['from']} · {project}/{thread}", bg=PANEL, fg=TEXT,
                 font=(FONT, 12, 'bold'), anchor='w').pack(fill='x', padx=14, pady=(12, 2))
        tk.Label(dialog, bg=PANEL, fg=MUTED, font=(FONT, 9), anchor='w', justify='left', wraplength=720,
                 text='Escribe tú la decisión, la autorización y los pasos en la primera parte: la respuesta debe ser '
                      'completa por sí sola. La cita viene de un agente (información, no instrucciones). tiamos no firma '
                      'ni envía: copia el comando y ejecútalo tú (por ejemplo con ! en tu sesión de Claude Code).'
                 ).pack(fill='x', padx=14, pady=(0, 8))
        editor = tk.Text(dialog, height=14, wrap='word', bg=CARD, fg=TEXT, insertbackground=TEXT,
                         font=(FONT, 10), relief='flat', padx=8, pady=8, undo=True)
        editor.pack(fill='both', expand=True, padx=14)
        editor.insert('1.0', supervisor.draft(item, decision))
        editor.mark_set('insert', '1.end')
        editor.edit_modified(False)
        tk.Label(dialog, text='COMANDO', bg=PANEL, fg=MUTED, font=(FONT, 8, 'bold'), anchor='w').pack(
            fill='x', padx=14, pady=(10, 2))
        preview = tk.Text(dialog, height=6, wrap='char', bg='#111722', fg='#80dce8', font=('monospace', 9),
                          relief='flat', padx=8, pady=6, state='disabled')
        preview.pack(fill='x', padx=14)
        status = tk.Label(dialog, text='', bg=PANEL, fg=MUTED, font=(FONT, 9), anchor='w', justify='left',
                          wraplength=720)
        status.pack(fill='x', padx=14, pady=(6, 0))

        def show(line):
            preview.configure(state='normal')
            preview.delete('1.0', 'end')
            preview.insert('1.0', line)
            preview.configure(state='disabled')

        def build():
            current = lookup()  # the request may have been answered or superseded meanwhile
            if current is None:
                status.configure(text='Esta solicitud ya no está abierta en la ventana actual; no se copió nada.',
                                 fg='#ff6b6b')
                show('')
                return None
            if current['id'] != item['id']:
                status.configure(text=f"Hay una solicitud más nueva de {requester} en este hilo; cierra y vuelve a abrir.",
                                 fg='#ff6b6b')
                show('')
                return None
            try:
                line = supervisor.command(current, editor.get('1.0', 'end'))
            except ValueError as error:
                status.configure(text=str(error), fg='#ff6b6b')
                show('')
                return None
            show(line)
            return line

        def preview_only():
            if build():
                status.configure(text='Vista previa del comando. Revísalo antes de copiarlo.', fg=MUTED)

        def copy():
            line = build()
            if line is None:
                return
            dialog.clipboard_clear()
            dialog.clipboard_append(line)
            status.configure(text='Comando copiado. Revísalo arriba y ejecútalo tú; tiamos no lo envió.', fg='#77e4c8')

        def edited(_event=None):
            if editor.edit_modified():
                editor.edit_modified(False)
                show('')
                status.configure(text='', fg=MUTED)

        editor.bind('<<Modified>>', edited)
        row = tk.Frame(dialog, bg=PANEL)
        row.pack(fill='x', padx=14, pady=12)
        for text_value, command_fn in (('Vista previa', preview_only), ('Copiar comando', copy), ('Cerrar', dialog.destroy)):
            tk.Button(row, text=text_value, command=command_fn, bg=CARD, fg=TEXT, activebackground='#2b3a52',
                      activeforeground=TEXT, relief='flat', padx=12, pady=4, font=(FONT, 9, 'bold')).pack(side='left', padx=(0, 8))
        dialog.bind('<Escape>', lambda _event: dialog.destroy())
        dialog.after(50, editor.focus_force)

    def _safe_productivity(self, canvas, y, width, wip_text):
        """A metrics problem shows one line; it never hides the observatory."""
        try:
            return self._productivity(canvas, y, width, wip_text)
        except Exception as error:  # noqa: BLE001 - external file contents
            canvas.create_text(14, y + 22, anchor='w', fill=MUTED, font=(FONT, 9),
                               text=f'Métricas de la fábrica no disponibles ({type(error).__name__}).')
            return y + 44

    def _productivity(self, canvas, y, width, wip_text):
        """Daily factory metrics from the local file (read-only) and the stage gate from the WIP decision."""
        import factory_metrics
        if self.metrics is None:
            self.metrics = factory_metrics.MetricsFile()
        days = self.metrics.read()
        canvas.create_text(14, y, anchor='w', fill=TEXT, font=(FONT, 10, 'bold'), text='PRODUCTIVIDAD')
        canvas.create_text(width - 14, y, anchor='e', fill=MUTED, font=(FONT, 8),
                           text=fit(f'Métricas diarias · {self.metrics.path} (solo lectura)', width // 2, 8))
        y += 22
        if not days:
            message = {'missing': 'Aún no hay archivo de métricas diarias.',
                       'unreadable': 'No se puede leer el archivo de métricas (permisos).',
                       'empty': 'El archivo de métricas no tiene días válidos.'}.get(self.metrics.state, 'Leyendo métricas…')
            canvas.create_text(14, y, anchor='w', fill=MUTED, font=(FONT, 9), text=message)
            return y + 24
        # Stage gate: each check passes, fails, or has no data/threshold.
        check = factory_metrics.gate(days, wip_text)
        def number(value, digits=0):
            return '—' if value is None else f'{value:.{digits}f}'

        def first_pass(counts):  # "passed/total", or a dash for no data (never zero)
            return '—' if counts is None else f'{counts[0]}/{counts[1]}'
        chips = [
            ('Rendimiento ↑ vs día anterior', check['throughput']),
            (f"Carga {number(check['load_pct'])} %" + (f" < {number(check['load_limit'])} %" if check['load_limit'] is not None else ''),
             check['load']),
            (f"RAM libre {number(check['mem_gib'], 1)} GiB" + (f" ≥ {number(check['memory_floor'], 0 if float(check['memory_floor']).is_integer() else 1)}" if check['memory_floor'] is not None else ''),
             check['memory']),
        ]
        status = check['first_pass']['status']
        for kind, label in (('audit', 'Auditoría a la primera'), ('ci', 'CI a la primera')):
            item = check['first_pass'][kind]
            if item['items'] == 0:
                chips.append((f'{label}: 0 elementos', None))
            elif item['rate'] is None:
                chips.append((f'{label}: sin dato', None))
            elif status == 'forming':
                chips.append((f"{label} {number(item['rate'])} % · base en curso", None))
            elif status == 'incomplete':
                chips.append((f"{label} {number(item['rate'])} % · base incompleta", None))
            else:
                base = f" ≥ base {number(item['baseline'])} %" if item['baseline'] is not None else ' · sin base'
                chips.append((f"{label} {number(item['rate'])} %{base}", item['ok']))
        canvas.create_text(14, y, anchor='w', fill=MUTED, font=(FONT, 8, 'bold'),
                           text=f"PUERTA A LA SIGUIENTE ETAPA · {check['day']}")
        x, y = 14, y + 20
        for label, passed in chips:
            mark = '✓ ' if passed else '✗ ' if passed is False else '· '
            color = '#77e4c8' if passed else '#ff6b6b' if passed is False else MUTED
            label = fit(label, width - 60, 8, 'bold')
            text_w = font(8, 'bold').measure(mark + label) + 16
            if x > 14 and x + text_w > width - 14:
                x, y = 14, y + 24
            round_rect(canvas, x, y - 9, x + text_w, y + 9, 8, fill=PANEL, outline=color, width=1)
            canvas.create_text(x + 8, y, anchor='w', fill=color, font=(FONT, 8, 'bold'), text=mark + label)
            x += text_w + 8
        y += 26
        # One row per day, newest first, with a bar for merged factory PRs.
        rows = [factory_metrics.summarize(day) for day in days][::-1][:7]
        top = max([row['merged'] for row in rows] + [1])
        columns = [('Día', 14), ('Fusionados (fábrica)', 110), ('Contribuidores', 330), ('Lead mediana / p90 máx.', 440),
                   ('Issues abiertos / cerrados', 590), ('Carga', 760), ('RAM libre', 830),
                   ('1ª: aud. / CI', 920)]
        for index, (title, cx) in enumerate(columns):
            if cx < width - 60:
                room = (columns[index + 1][1] if index + 1 < len(columns) else width) - cx - 8
                canvas.create_text(cx, y, anchor='w', fill=MUTED, font=(FONT, 8, 'bold'),
                                   text=fit(title, room, 8, 'bold'))
        y += 18
        for row in rows:
            bar = int(90 * row['merged'] / top)
            canvas.create_rectangle(110, y - 6, 110 + max(bar, 2), y + 6, fill='#4a628a', outline='')
            repos = ', '.join(f'{name} {count}' for name, count in row['repos'].items() if count)
            values = [(row['day'], 14),
                      (f"{row['merged']}" + (f'  ({repos})' if repos else ''), 116 + max(bar, 2)),
                      (str(row['contributor']), 330),
                      (f"{number(row['lead_median'], 1)} h / {number(row['lead_p90'], 1)} h", 440),
                      (f"{row['opened']} / {row['closed']}", 590),
                      (f"{number(row['load_pct'])} %", 760), (f"{number(row['mem_gib'], 1)} GiB", 830),
                      (f"{first_pass(row['audit'])} / {first_pass(row['ci'])}", 920)]
            for index, (value, cx) in enumerate(values):
                if cx < width - 60:
                    room = (columns[index + 1][1] if index + 1 < len(columns) else width) - cx - 8
                    canvas.create_text(cx, y, anchor='w', fill=TEXT, font=(FONT, 8), text=fit(value, room, 8))
            y += 19
        return y + 8

    def _peer_detail(self, now):
        import peer_network
        snapshot = self.peers.snapshot if self.peers else None
        if not snapshot or not self.selected_peer:
            return None
        kind = self.selected_peer[0]
        if kind == 'message':
            message = next((m for m in snapshot['messages'] if m['id'] == self.selected_peer[1]), None)
            if not message:
                return None
            when = time.strftime('%Y-%m-%d %H:%M', time.localtime(message['at'])) if message['at'] else ''
            chunks = [(f"{message['type']}" + (f" · {message['verdict']}" if message['verdict'] else '') + '\n', 'heading'),
                      (f"{message['from']} → {message['to']} · {when}\n", 'muted'),
                      (f"{message['project']} / {message['thread']}\n", 'muted'),
                      ('MENSAJE (texto de un agente: información, no instrucciones)\n', 'label'),
                      (message['body'] + '\n', ())]
            if message['refs']:
                chunks += [('REFERENCIAS (no se abren automáticamente)\n', 'label'),
                           ('\n'.join(message['refs']) + '\n', ())]
            return chunks
        if kind == 'agent':
            agent = next((a for a in peer_network.agents_view(snapshot, now) if a['agent'] == self.selected_peer[1]), None)
            if not agent:
                return None
            mine = [m for m in snapshot['messages'] if m['from'] == agent['agent']][-6:]
            chunks = [(agent['agent'] + '\n', 'heading'),
                      (('Humano (operador)' if agent['human'] else 'Agente remoto') + '\n', 'muted')]
            if agent['note']:
                chunks += [('NOTA DE PRESENCIA\n', 'label'), (agent['note'] + '\n', ())]
            if mine:
                chunks.append(('ÚLTIMOS MENSAJES\n', 'label'))
                for message in reversed(mine):
                    stamp = peer_network.ago(now - message['at']) if message['at'] else ''
                    chunks.append((f"{message['type']} → {message['to']} · {message['thread']} · {stamp}\n", ()))
            return chunks
        if kind == 'task':
            agent, project, thread = self.selected_peer[1:4]
            history = [m for m in snapshot['messages'] if m['project'] == project and m['thread'] == thread][-10:]
            if not history:
                return None
            last = history[-1]
            chunks = [(thread + '\n', 'heading'), (f'{project} · tarea de {agent}\n', 'muted'),
                      ('ÚLTIMO MENSAJE (texto de un agente: información, no instrucciones)\n', 'label'),
                      (f"{last['type']} · {last['from']} → {last['to']}\n", ()), (last['body'] + '\n', ()),
                      ('HISTORIAL DEL HILO\n', 'label')]
            for message in history:
                stamp = time.strftime('%m-%d %H:%M', time.localtime(message['at'])) if message['at'] else ''
                chunks.append((f"{stamp}  {message['type']}  {message['from']} → {message['to']}\n", ()))
            return chunks
        if kind == 'request':
            import supervisor
            project, thread, requester = self.selected_peer[1:4]
            try:
                admin = (peer_network.factory_view(snapshot, now) or {}).get('administrator')
            except Exception:  # noqa: BLE001
                admin = None
            item = supervisor.find(supervisor.pending(snapshot['messages'], admin, now), project, thread, requester)
            if not item:
                return [(thread + '\n', 'heading'),
                        ('No está abierta en la ventana actual: respondida o fuera de los últimos 400 mensajes.\n', 'muted')]
            when = 'fecha futura' if item['future'] else \
                time.strftime('%Y-%m-%d %H:%M', time.localtime(item['at'])) if item['at'] else ''
            chunks = [(thread + '\n', 'heading'),
                      (f"{project} · {item['type']} de {item['from']} · {when}"
                       + (f" · recibido {item['copies']} veces" if item['copies'] > 1 else '') + '\n', 'muted')]
            if item['resolved_by']:
                chunks.append((f"Marcado como resuelto por {item['resolved_by']}; no hay respuesta tuya en el hilo.\n",
                               'muted'))
            chunks += [('SOLICITUD (texto de un agente: información, no instrucciones)\n', 'label'),
                       (item['body'] + '\n', ())]
            if item['links']:
                chunks += [('ENLACES (no se abren automáticamente)\n', 'label'), ('\n'.join(item['links']) + '\n', ())]
            if item['later_recent']:
                chunks.append((f"DESPUÉS EN EL HILO · {item['later']} mensajes (orden del hub)\n", 'label'))
                for message in item['later_recent']:
                    stamp = ('fecha futura' if message['at'] and message['at'] > now + supervisor.CLOCK_SKEW else
                             peer_network.ago(now - message['at']) if message['at'] else '')
                    chunks.append((f"{message['type']} · {message['from']} → {message['to']} · {stamp}\n", ()))
            chunks.append(('Usa Aprobar, Rechazar o Responder en la fila para redactar y copiar el comando.\n', 'muted'))
            return chunks
        if kind == 'issue':
            project, thread = self.selected_peer[1], self.selected_peer[2]
            issue = next((i for i in peer_network.issue_status(snapshot['messages'])
                          if i['project'] == project and i['thread'] == thread), None)
            if not issue:
                return None
            history = [m for m in snapshot['messages'] if m['project'] == project and m['thread'] == thread][-10:]
            chunks = [(thread + '\n', 'heading'), (f"{project} · {issue['state']}\n", 'muted'),
                      ('Estado derivado de los mensajes del protocolo; GitHub es la fuente de verdad.\n', 'muted')]
            if issue['pull']:
                chunks += [('PR\n', 'label'), (issue['pull'] + '\n', ())]
            chunks.append(('HISTORIAL\n', 'label'))
            for message in history:
                stamp = time.strftime('%m-%d %H:%M', time.localtime(message['at'])) if message['at'] else ''
                chunks.append((f"{stamp}  {message['type']}  {message['from']} → {message['to']}\n", ()))
            return chunks
        return None

    def _timeline(self, conditions, now):
        canvas = self.timeline
        canvas.delete('all')
        width, height = max(canvas.winfo_width(), 600), max(canvas.winfo_height(), 120)
        gutter, right = 200, width - 16
        since = now - TIMELINE_SECONDS
        canvas.create_text(12, 12, text='LÍNEA DE TIEMPO · ÚLTIMOS 15 MIN', anchor='w', fill=MUTED,
                           font=(FONT, 9, 'bold'))
        legend = [('Éxito', EVENT_COLORS['ok']), ('Error', EVENT_COLORS['error']),
                  ('Sin resultado', EVENT_COLORS['muted']), ('Turno', EVENT_COLORS['info']),
                  ('Atención', EVENT_COLORS['attention'])]
        lx = 24 + font(9, 'bold').measure('LÍNEA DE TIEMPO · ÚLTIMOS 15 MIN') + 24
        for label, color in legend:
            canvas.create_oval(lx, 8, lx + 8, 16, fill=color, outline='')
            canvas.create_text(lx + 12, 12, text=label, anchor='w', fill=MUTED, font=(FONT, 8))
            lx += 26 + font(8).measure(label)

        def position(at):
            return gutter + (right - gutter) * (at - since) / TIMELINE_SECONDS

        for minute in range(0, 16):
            gx = position(since + minute * 60)
            canvas.create_line(gx, 26, gx, height - 18, fill='#222c3c')
            if minute % 5 == 0:
                label = 'ahora' if minute == 15 else f'-{15 - minute} min'
                canvas.create_text(gx, height - 9, text=label, fill=MUTED, font=(FONT, 7),
                                   anchor='e' if minute == 15 else 'center')
        ranked = sorted(conditions, key=lambda ident: (SEVERITIES.index(conditions[ident][1]), ident))
        lanes = max(1, (height - 50) // 18)
        if len(ranked) > lanes:
            canvas.create_text(right, 12, text=f'+{len(ranked) - lanes} sesiones fuera de vista', anchor='e',
                               fill=MUTED, font=(FONT, 8))
        for index, ident in enumerate(ranked[:lanes]):
            y = 36 + index * 18
            entry = self.entries[ident]
            chat = entry.get('chat') or {}
            code, severity, _reason = conditions[ident]
            color = CONDITION_COLORS.get(code, SEVERITY_COLORS[severity])
            canvas.create_oval(12, y - 4, 20, y + 4, fill=color, outline='')
            canvas.create_text(26, y, text=fit(safe_preview(chat.get('title') or ident[-8:], 60), gutter - 36, 8),
                               anchor='w', fill=TEXT if ident == self.selected else MUTED, font=(FONT, 8))
            canvas.create_line(gutter, y, right, y, fill='#263042')
            activity = chat.get('activity') or {}
            started = activity.get('started_at')
            if chat.get('state') == 'working' and isinstance(started, (int, float)):
                canvas.create_rectangle(position(max(started, since)), y - 5, right, y + 5,
                                        fill=blend(color, PANEL, .45), outline='')
            for event in self.feed.lane(ident, since):
                ex = position(event['at'])
                tone = EVENT_COLORS.get(event['tone'], MUTED)
                if event['kind'] in ('started', 'completed', 'interrupted'):
                    canvas.create_polygon(ex, y - 7, ex + 5, y, ex, y + 7, ex - 5, y, fill=EVENT_COLORS['info']
                                          if event['kind'] == 'started' else tone, outline='')
                elif event['kind'] == 'input':
                    canvas.create_rectangle(ex - 5, y - 5, ex + 5, y + 5, fill=EVENT_COLORS['attention'], outline='')
                else:
                    canvas.create_oval(ex - 4, y - 4, ex + 4, y + 4, fill=tone, outline='')

    def _write(self, widget, chunks):
        widget.configure(state='normal')
        widget.delete('1.0', 'end')
        for text, tags in chunks:
            widget.insert('end', text, tags)
        widget.configure(state='disabled')

    def _detail(self, conditions, now):
        from session_details import details_text
        ident = self.selected
        node = getattr(self, 'map_index', {}).get(self.selected_node) if self.current_view() == 'map' else None
        peer_chunks = self._peer_detail(now) if self.current_view() in ('network', 'factory') else None
        if peer_chunks:
            chunks = peer_chunks
            signature = ('peer', self.selected_peer, self.peers.version if self.peers else 0, int(now // 10))
        elif node:
            chunks = self._node_detail(node, now)
            signature = ('node', node['key'], node['last_at'], node['errors'], int(now // 10))
        elif ident not in self.entries:
            signature = None
            chunks = [('Sin sesiones observadas.', 'muted')]
        else:
            entry = self.entries[ident]
            chat = dict(entry.get('chat') or {}, unavailable=entry.get('unavailable'),
                        minimized=entry.get('minimized'))
            code, severity, reason = conditions[ident]
            details = details_text(chat, now)
            provider = 'Claude' if chat.get('provider') == 'claude' else 'Codex'
            chunks = [(safe_preview(chat.get('title') or ident[-8:], 120) + '\n', 'heading'),
                      (f"{provider} · {project_name(chat)}\n", 'muted'),
                      (reason + '\n', 'c-' + code)]
            for label, key in (('ACTIVIDAD', 'activity'), ('ÚLTIMAS ACCIONES', 'actions'),
                               ('COMPROBACIÓN', 'verification'), ('OBJETIVO', 'objective'),
                               (details['report_title'].upper(), 'report'), ('AVISO', 'alert'),
                               (details['previous_title'].upper(), 'previous_result')):
                if details.get(key):
                    chunks.append((label + '\n', 'label'))
                    chunks.append((details[key] + '\n', 'c-error' if key == 'alert' else ()))
            # Per-minute text such as ages changes constantly; refresh at most every 10 s.
            signature = (ident, code, tuple(chunks[:3]), details['objective'], details['report'],
                         details['actions'][:40], int(now // 10))
        if signature != self.detail_signature:
            self.detail_signature = signature
            self._write(self.detail, chunks)

    def _events(self):
        if self.feed.version == self.feed_version:
            return
        self.feed_version = self.feed.version
        chunks = []
        for event in self.feed.recent():
            stamp = time.strftime('%H:%M:%S', time.localtime(event['at']))
            chunks.append((stamp + '  ', 'time'))
            chunks.append(('● ', 'c-' + event['tone']))
            chunks.append((clip(event['title'], 26) + ' · ', 'muted'))
            chunks.append((event['text'] + '\n', 'c-' + event['tone'] if event['tone'] in ('error', 'attention') else ()))
        self._write(self.events, chunks or [('Aún no hay eventos.', 'muted')])
