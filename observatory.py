"""Full-screen observatory: agents grouped by working directory, with events.

The model half (conditions, event feed and room layout) is independent of Tk
and only interprets the bounded summaries already produced by the readers. It
never reads terminal contents. The view half draws on a single Tk window that
opens full screen and can switch to a regular window.
"""
from __future__ import annotations

from collections import deque
import math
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
                    'result': '#c2dd7b', 'working': '#77e4c8', 'tool_wait': '#80bfff',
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
    if code in ('working', 'tool_wait'):
        if latest.get('outcome') == 'error':
            return 'error', 'problem', 'La última herramienta informó un error'
        updated = activity.get('updated_at')
        if isinstance(updated, (int, float)) and math.isfinite(updated) and now - updated >= QUIET_AFTER:
            return 'quiet', 'problem', f'Sin señales nuevas hace {time_text(now - updated)}'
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
            state = {'code': code, 'title': title, 'started_at': activity.get('started_at'),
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


BG = '#0f141d'
PANEL = '#161d29'
CARD = '#1c2534'
TEXT = '#e0e8f3'
MUTED = '#8a98ad'
FONT = 'Segoe UI'
NORMAL_CARD = (300, 196)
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
                 hotkeys=lambda: {}, available=lambda: True):
        self.root, self.entries = root, entries
        self.pending, self.open_session = pending, open_session
        self.acknowledge_session, self.on_visibility = acknowledge_session, on_visibility
        self.hotkeys, self.available = hotkeys, available
        self.feed = EventFeed()
        self.window = None
        self.fullscreen = True
        self.selected = None
        self.sprites = {}
        self.animated = []
        self.pulsing = []
        self.hits = []
        self.dirty = True
        self.feed_version = -1
        self.detail_signature = None
        self.scroll = 0

    # Model ---------------------------------------------------------------
    def observe(self, chats, now=None):
        self.feed.observe(chats, now)
        self.dirty = True

    def visible(self):
        return self.window is not None and self.window.state() != 'withdrawn'

    def status(self):
        return {'visible': self.visible(), 'fullscreen': self.fullscreen if self.visible() else False,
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
            self.window.attributes('-fullscreen', False)
            self.window.withdraw()
            self.on_visibility(False)
        return 'break'

    def toggle_fullscreen(self, _event=None):
        self.fullscreen = not self.fullscreen
        self._apply_mode()
        self.dirty = True
        return 'break'

    def _apply_mode(self):
        from avatar_layout import monitor_work_area
        try:
            left, top, right, bottom = monitor_work_area()
        except Exception:
            left, top = 0, 0
            right, bottom = self.window.winfo_screenwidth(), self.window.winfo_screenheight()
        if self.fullscreen:
            self.window.geometry(f'{right - left}x{bottom - top}{left:+d}{top:+d}')
            self.window.attributes('-fullscreen', True)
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
        self.header = tk.Canvas(window, height=86, bg=BG, highlightthickness=0)
        self.header.grid(row=0, column=0, columnspan=2, sticky='ew')
        self.body = tk.Canvas(window, bg=BG, highlightthickness=0)
        self.body.grid(row=1, column=0, sticky='nsew', padx=(12, 6))
        side = tk.Frame(window, bg=PANEL, width=400)
        side.grid(row=1, column=1, rowspan=2, sticky='ns', padx=(6, 12), pady=(0, 12))
        side.grid_propagate(False)
        side.rowconfigure(3, weight=1)
        side.columnconfigure(0, weight=1)
        title = dict(bg=PANEL, fg=MUTED, font=(FONT, 9, 'bold'), anchor='w', padx=12)
        tk.Label(side, text='SESIÓN SELECCIONADA', **title).grid(row=0, column=0, sticky='ew', pady=(10, 2))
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
        self.timeline = tk.Canvas(window, height=176, bg=PANEL, highlightthickness=0)
        self.timeline.grid(row=2, column=0, sticky='ew', padx=(12, 6), pady=(8, 12))
        for sequence in ('<Escape>', '<Control-Alt-f>', '<Control-Alt-F>'):
            window.bind(sequence, lambda _event: self.hide())
        window.bind('<F11>', self.toggle_fullscreen)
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
        self.dirty = True
        return 'break'

    def _hit(self, event):
        y = event.y + self.scroll
        for x1, y1, x2, y2, ident in reversed(self.hits):
            if x1 <= event.x <= x2 and y1 <= y <= y2:
                return ident
        return None

    def _click(self, event, double):
        ident = self._hit(event)
        if ident is None or ident not in self.entries:
            return
        self.selected = ident
        self.dirty = True
        if double:
            self.hide()
            self.open_session(ident)

    def _context(self, event):
        ident = self._hit(event)
        if ident is None or ident not in self.entries:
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
        self.pulsing = []
        self._header(conditions, now)
        self._rooms(conditions, now, number)
        self._timeline(conditions, now)
        self._detail(conditions, now)
        self._events()

    def _header(self, conditions, now):
        canvas = self.header
        canvas.delete('all')
        width = max(canvas.winfo_width(), 900)
        canvas.create_text(24, 26, text='tiamos · Observatorio de agentes', anchor='w', fill=TEXT,
                           font=(FONT, 18, 'bold'))
        hotkeys = self.hotkeys() or {}
        hints = ['Esc cerrar', 'F11 ventana / pantalla completa', 'Doble clic: ir a la terminal',
                 'Clic derecho: acciones']
        if hotkeys.get('observatory'):
            hints.insert(1, hotkeys['observatory'] + ' alternar')
        if hotkeys.get('toggle_visibility'):
            hints.append(hotkeys['toggle_visibility'] + ' avatares flotantes')
        canvas.create_text(24, 54, text='  ·  '.join(hints), anchor='w', fill=MUTED, font=(FONT, 9))
        canvas.create_text(width - 24, 26, text=time.strftime('%H:%M:%S'), anchor='e', fill=TEXT,
                           font=(FONT, 18, 'bold'))
        canvas.create_text(width - 24, 54, text='Sin conexión con los lectores' if not self.available()
                           else f'{len(conditions)} sesiones observadas', anchor='e',
                           fill=SEVERITY_COLORS['problem'] if not self.available() else MUTED, font=(FONT, 9))
        counts = {severity: 0 for severity in SEVERITIES}
        for _code, severity, _reason in conditions.values():
            counts[severity] += 1
        x = 24 + font(18, 'bold').measure('tiamos · Observatorio de agentes') + 32
        for severity in SEVERITIES:
            if not counts[severity]:
                continue
            label = f'{SEVERITY_LABELS[severity]} {counts[severity]}'
            chip_width = 34 + font(9, 'bold').measure(label)
            if x + chip_width > width - 150:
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
        canvas.create_line(16, 84, width - 16, 84, fill='#243044')

    def _sprite(self, ident, entry, visual, compact):
        from avatar_personality import render_frames
        from PIL import Image, ImageTk
        size = (88, 57) if compact else (120, 78)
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
                text = fit(f'{label} · {reason}', 440, 9)
                item_width = 40 + font(9).measure(text)
                if x + item_width > width - 12:
                    x, y = 12, y + 38
                color = CONDITION_COLORS.get(code, SEVERITY_COLORS['problem'])
                box = round_rect(canvas, x, y, x + item_width, y + 30, 10, fill=CARD, outline=color, width=2)
                canvas.create_oval(x + 10, y + 11, x + 18, y + 19, fill=color, outline='')
                canvas.create_text(x + 26, y + 15, text=text, anchor='w', fill=TEXT, font=(FONT, 9))
                self.hits.append((x, y + self.scroll, x + item_width, y + 30 + self.scroll, ident))
                if code == 'input':
                    self.pulsing.append((canvas, box, (color, '#ffffff')))
                x += item_width + 8
            strip = y + 38 - top
        offset = top + strip + 4
        groups = group_by_project({ident: (project_name(self.entries[ident].get('chat') or {}),
                                           conditions[ident][1],
                                           str((self.entries[ident].get('chat') or {}).get('title') or ''))
                                   for ident in conditions})
        counts = [len(idents) for _project, idents, _worst in groups]
        compact = False
        rooms, total = layout_rooms(counts, width, NORMAL_CARD)
        if total > height - strip and len(conditions) > 1:
            compact = True
            rooms, total = layout_rooms(counts, width, COMPACT_CARD)
        card_width, card_height = COMPACT_CARD if compact else NORMAL_CARD
        if not groups:
            canvas.create_text(width // 2, offset + 120, fill=MUTED, font=(FONT, 13),
                               text='Abre Codex o Claude CLI para ver a tus agentes trabajar aquí.')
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
        phase = (activity.get('phase') or 'En espera') if chat.get('state') == 'working' else details['activity'].split('\n')[0]
        canvas.create_text(x + 12, lines_y, text=fit('▸ ' + phase, width - 24, 9), anchor='nw', fill=TEXT,
                           font=(FONT, 9))
        started = activity.get('started_at')
        facts = []
        if chat.get('state') == 'working' and started:
            facts.append('turno ' + time_text(now - started))
        if activity.get('action_count'):
            facts.append(f"{activity['action_count']} acciones")
        if activity.get('updated_at'):
            facts.append('señal hace ' + time_text(now - activity['updated_at']))
        canvas.create_text(x + 12, lines_y + 18, text=fit(' · '.join(facts) or 'Sin actividad reciente',
                           width - 24, 8), anchor='nw', fill=MUTED, font=(FONT, 8))
        limit = 1 if compact else 3
        for index, action in enumerate((activity.get('actions') or [])[:limit]):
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
                canvas.create_text(gx, height - 9, text=label, fill=MUTED, font=(FONT, 7))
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
        if ident not in self.entries:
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
