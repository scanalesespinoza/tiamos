"""Active/inactive grouping, recency order and the attention spotlight.

Recency follows meaningful session events only (a turn started, finished or
was interrupted, or the agent asked for an answer), not every tool action, so
companions keep their places while they work.
"""
import math

from session_status import status_code

ACTIVE = ('working', 'input', 'tool_wait', 'delegated')
DIVIDER = '__group_divider__'


def _time(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0:
        return float(value)
    return 0.0


def is_active(chat):
    return status_code(chat) in ACTIVE


def finished_at(chat):
    """When the latest turn ended, or 0 while working or when unknown."""
    if is_active(chat):
        return 0.0
    activity = chat.get('activity') or {}
    return max(_time(activity.get('finished_at')), _time(activity.get('last_completed_at')),
               _time(activity.get('last_interrupted_at')))


def event_at(chat, input_since=0.0):
    activity = chat.get('activity') or {}
    return max(_time(activity.get('started_at')), _time(activity.get('finished_at')),
               _time(activity.get('last_completed_at')), _time(activity.get('last_interrupted_at')),
               _time(input_since) if status_code(chat) == 'input' else 0.0)


def groups(chats, input_since=None):
    """Return ``(active, inactive, times)``; each group newest first."""
    input_since = input_since or {}
    times = {ident: event_at(chat, input_since.get(ident, 0)) for ident, chat in chats.items()}
    order = sorted(chats, key=lambda ident: (-times[ident], ident))
    active = [ident for ident in order if is_active(chats[ident])]
    inactive = [ident for ident in order if not is_active(chats[ident])]
    return active, inactive, times


def ago_text(seconds, compact=False):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return 'recién' if compact else 'hace menos de 1 min'
    if seconds < 3600:
        return f'hace {seconds // 60} min'
    if seconds < 86400:
        return f'hace {seconds // 3600} h' if compact else f'hace {seconds // 3600} h {seconds % 3600 // 60:02d} min'
    return f'hace {seconds // 86400} d'


class Spotlight:
    """The newest event blinks until the operator attends to its session."""

    def __init__(self):
        self.seen = {}
        self.ready = False
        self.current = None

    def update(self, times):
        if not self.ready:
            # Events from before startup are a baseline, not news.
            self.seen, self.ready = dict(times), True
        self.seen = {ident: value for ident, value in self.seen.items() if ident in times}
        newest = max(times, key=lambda ident: (times[ident], ident), default=None)
        self.current = newest if newest and times[newest] > self.seen.get(newest, 0.0) else None
        return self.current

    def attend(self, ident, times):
        if ident in times:
            self.seen[ident] = max(self.seen.get(ident, 0.0), times[ident])
            if self.current == ident:
                self.current = None


class GroupDivider:
    """A thin marker between the active and inactive companions."""

    def __init__(self, root, background='#263447'):
        import tkinter as tk
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.title('tiamos · Separador')
        self.window.overrideredirect(True)
        self.window.attributes('-topmost', True)
        self.canvas = tk.Canvas(self.window, bg=background, highlightthickness=0, width=12, height=76)
        self.canvas.pack(fill='both', expand=True)
        self.background = background
        self.geometry = None

    def place(self, x, y, width, height):
        geometry = f'{width}x{height}{x:+d}{y:+d}'
        if geometry != self.geometry:
            self.geometry = geometry
            self.window.geometry(geometry)
            self.canvas.configure(width=width, height=height)
            self.canvas.delete('all')
            if width < height:
                self.canvas.create_line(width / 2, 6, width / 2, height - 6, fill='#869bb2', dash=(3, 3), width=2)
            else:
                self.canvas.create_line(6, height / 2, width - 6, height / 2, fill='#869bb2', dash=(3, 3), width=2)
        if self.window.state() == 'withdrawn':
            self.window.deiconify()

    def hide(self):
        if self.window.state() != 'withdrawn':
            self.window.withdraw()

    def visible(self):
        return self.window.state() != 'withdrawn'
