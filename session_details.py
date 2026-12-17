"""A single, non-activating hover card for local session understanding."""
import time
import os
from session_activity import safe_preview, time_text
from session_metrics import profile_text
from profile_charts import ProfileChart
from session_status import status_code, status_label
from session_verification import verification_text


def card_position(anchor, size, area, gap=10, obstacles=(), preferred=None):
    left, top, right, bottom = area
    x, y, width, height = anchor
    card_width, card_height = size
    center_x = x + width // 2 - card_width // 2
    center_y = y + height // 2 - card_height // 2
    candidates = [(center_x, y + height + gap), (center_x, y - card_height - gap),
        (x - card_width - gap, center_y), (x + width + gap, center_y)]

    def clamp(point):
        return (max(left, min(point[0], right - card_width)),
            max(top, min(point[1], bottom - card_height)))

    def overlap(point):
        cx, cy = point
        return sum(max(0, min(cx + card_width, ox + ow) - max(cx, ox)) *
            max(0, min(cy + card_height, oy + oh) - max(cy, oy))
            for ox, oy, ow, oh in (anchor, *obstacles))

    if preferred is not None and clamp(preferred) == preferred and overlap(preferred) == 0:
        return preferred
    return min(map(clamp, candidates), key=overlap)


def details_text(chat, now=None):
    now = time.time() if now is None else now
    activity = chat.get('activity') or {}
    terminal = chat.get('terminal') or {}
    unavailable = bool(chat.get('unavailable'))
    working = chat.get('state') == 'working'
    code = status_code(chat)
    state = status_label(chat)
    if code == 'closed':
        state += ' · doble clic para reanudar'
    elif chat.get('minimized'):
        state += ' · terminal minimizada'
    started = activity.get('started_at')
    finished = activity.get('finished_at')
    if unavailable:
        state = 'Sin conexión · última información disponible'
    duration = ''
    if started:
        end = now if working else finished
        if working and unavailable:
            end = chat.get('observed_at') or started
        if end:
            prefix = 'Duración del último turno · '
            if working:
                prefix = 'Duración observada · ' if unavailable else 'Turno en curso · '
            duration = prefix + time_text(end - started)
    updated = activity.get('updated_at')
    observed = 'Sin actividad reciente disponible'
    if updated:
        observed = f"Última señal · hace {time_text(now - updated)}"
    phase = activity.get('phase') or 'En espera'
    if not working and not finished:
        phase = 'Sin turno en curso'
    if unavailable:
        phase = 'Última fase observada · ' + phase
    lines = [phase, observed]
    from session_status import background_text
    delegated = background_text(chat)
    if delegated:
        if code == 'delegated':
            lines[0] = 'Coordinando trabajo en segundo plano'
        lines.append('En segundo plano · ' + delegated)
        for item in ((activity.get('background') or {}).get('items') or [])[:3]:
            kind = {'agent': 'Subagente', 'workflow': 'Flujo', 'shell': 'Comando', 'monitor': 'Monitor'}.get(item.get('kind'), 'Tarea')
            seen = item.get('last_activity')
            lines.append(f"• {kind}{' · ' + item['description'] if item.get('description') else ''}"
                         + (f' · actividad hace {time_text(now - seen)}' if isinstance(seen, (int, float)) else ''))
        background_updated = (activity.get('background') or {}).get('updated_at')
        if isinstance(background_updated, (int, float)) and (not updated or background_updated > updated):
            lines[1] = f'Última señal · hace {time_text(now - background_updated)} (segundo plano)'
    if terminal.get('elevated') and not activity:
        lines = ['CLI administrativo detectado en tu escritorio.',
                 'Su actividad interna no está disponible; selecciona su pestaña para revisarla.']
    if duration:
        lines.append(duration)
    count = activity.get('action_count', 0)
    if count:
        turn_label = 'el turno observado' if unavailable else 'este turno' if working else 'el último turno'
        action_label = 'acción observada' if count == 1 else 'acciones observadas'
        lines.append(f'{count} {action_label} en {turn_label}')
    verification = activity.get('verification') or {}
    check_at = verification.get('check_at')
    check_text = verification_text(verification, time_text(max(0, now - check_at)) if check_at else '')
    actions = []
    for action in activity.get('actions', [])[:3]:
        mark = {'ok': '✓', 'error': '!', 'info': '·'}.get(action.get('outcome'), '·')
        actions.append(f"{mark} {action['label']} · hace {time_text(now - action['at'])}")
    report = activity.get('progress') if working else activity.get('final') or activity.get('progress')
    latest = (activity.get('actions') or [{}])[0]
    alert = ''
    if latest.get('outcome') == 'error':
        alert = 'La última herramienta informó un error.' + (' La sesión sigue trabajando.' if working else '')
    if unavailable:
        alert = 'No se pudo actualizar la sesión. Los detalles pueden estar desactualizados.'
    previous_result = ''
    if started and activity.get('last_completed_at') and activity['last_completed_at'] < started:
        previous_result = activity.get('last_result') or 'El turno anterior terminó sin un resumen final disponible. Consulta la terminal.'
    return {'state': state, 'activity': '\n'.join(lines), 'actions': '\n'.join(actions),
        'verification': check_text,
        'objective': activity.get('objective') or '', 'report': report or '', 'alert': alert,
        'previous_title': 'Resultado comunicado en el turno anterior' if previous_result else '',
        'previous_result': previous_result,
        'report_title': 'Último avance comunicado' if working or not activity.get('final') else 'Último resultado comunicado'}


def compact_caption(chat, full=True):
    from session_status import background_count
    code = status_code(chat)
    if code == 'delegated':
        count = background_count(chat)
        return (f'{count} tarea en curso' if count == 1 else f'{count} tareas en curso') if full else f'Delegó · {count}'
    if code != 'working':
        return status_label(chat, full)
    phase = (chat.get('activity') or {}).get('phase', '')
    for match, caption in [('Pruebas', 'Validando'), ('Edición', 'Editando'),
        ('Compilación', 'Compilando'), ('Investigación', 'Investigando'),
        ('Exploración', 'Explorando'), ('Git', 'Git'), ('Publicación', 'Publicando'),
        ('Revisión', 'Revisando'), ('Revisando', 'Revisando'), ('Inspección', 'Inspección')]:
        if match in phase:
            return caption
    return 'Analizando' if phase.startswith('Analizando') else 'Trabajando' if full else 'Activo'


class DetailsCard:
    def __init__(self, root, entries, open_chat, on_view=None):
        import tkinter as tk
        self.root, self.entries, self.open_chat = root, entries, open_chat
        self.on_view = on_view
        self.ident = None
        self.pinned = False
        self.pending = None
        self.leave_pending = None
        self.target = None
        self.signature = None
        self.placement_context = None
        self.location = None
        self.profile = False
        self.graphical = True
        self.hover_suspended = False
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.title('tiamos · Detalles')
        self.window.overrideredirect(True)
        self.window.attributes('-topmost', True)
        self.window.configure(bg='#111925', highlightthickness=1, highlightbackground='#537389')
        self.body = tk.Frame(self.window, bg='#111925', padx=15, pady=12)
        self.body.pack(fill='both', expand=True)
        self.labels = {}
        header = tk.Frame(self.body, bg='#111925')
        header.pack(fill='x')
        tk.Button(header, text='×', command=self.hide, takefocus=False, bg='#111925', fg='#c3d3e5',
            relief='flat', borderwidth=0, width=2, font=('Segoe UI', 11), cursor='hand2').pack(side='right', padx=(8, 0))
        self.pin_button = tk.Button(header, text='Fijar', command=self.toggle_pin, takefocus=False,
            bg='#223347', fg='#c3d3e5', relief='flat', borderwidth=0, width=6, font=('Segoe UI', 8), cursor='hand2')
        self.pin_button.pack(side='right')
        self.labels['project'] = tk.Label(header, bg='#111925', fg='#77e4c8', font=('Segoe UI Semibold', 10),
            anchor='w', justify='left', wraplength=240)
        self.labels['project'].pack(side='left', fill='x', expand=True)
        content = tk.Frame(self.body, bg='#111925')
        content.pack(fill='x')
        content.columnconfigure(0, weight=1)
        for row, (name, color, font) in enumerate([('title', '#eef3fb', ('Segoe UI Semibold', 11)),
            ('state', '#77e4c8', ('Segoe UI', 9)), ('objective_title', '#869bb2', ('Segoe UI', 8)),
            ('objective', '#e0e8f3', ('Segoe UI', 9)), ('activity_title', '#869bb2', ('Segoe UI', 8)),
            ('activity', '#c3d3e5', ('Segoe UI', 9)), ('alert', '#f0bd75', ('Segoe UI', 9)),
            ('actions', '#c3d3e5', ('Segoe UI', 9)),
            ('verification', '#c3d3e5', ('Segoe UI', 9)),
            ('report_title', '#869bb2', ('Segoe UI', 8)), ('report', '#e0e8f3', ('Segoe UI', 9)),
            ('previous_title', '#869bb2', ('Segoe UI', 8)), ('previous_result', '#c3d3e5', ('Segoe UI', 9)),
            ('profile_level', '#77e4c8', ('Segoe UI Semibold', 10)),
            ('profile_today', '#e0e8f3', ('Segoe UI', 9)),
            ('profile_quality', '#c3d3e5', ('Segoe UI', 9)),
            ('profile_history', '#c3d3e5', ('Segoe UI', 9)),
            ('profile_note', '#869bb2', ('Segoe UI', 8))]):
            widget = tk.Label(content, bg='#111925', fg=color, font=font, anchor='w',
                justify='left', wraplength=350, borderwidth=0)
            self.labels[name] = widget
            if name == 'profile_today':
                self.chart_row = row
            widget.grid(row=row, column=0, sticky='ew', pady=(8 if name.endswith('_title') or name == 'title' else 3, 0))
        self.chart = ProfileChart(content)
        footer = tk.Frame(self.body, bg='#111925')
        footer.pack(fill='x', pady=(12, 0))
        self.profile_button = tk.Button(footer, text='Perfil · XP', command=self.toggle_profile, takefocus=False,
            bg='#223347', fg='#d9eee8', relief='flat', font=('Segoe UI', 9), cursor='hand2', pady=5)
        self.profile_button.pack(side='left', padx=(0, 8))
        self.graph_button = tk.Button(footer, text='Cifras', command=self.toggle_charts, takefocus=False,
            bg='#223347', fg='#d9eee8', relief='flat', font=('Segoe UI', 9), cursor='hand2', pady=5)
        self.terminal_button = tk.Button(footer, text='Ir a la terminal ↗', command=self.activate, takefocus=False,
            bg='#223347', fg='#d9eee8', activebackground='#34516a', activeforeground='white',
            relief='flat', font=('Segoe UI', 9), cursor='hand2', pady=5)
        self.terminal_button.pack(side='left', fill='x', expand=True)
        self.window.bind('<Enter>', lambda event: self.cancel_leave())
        self.window.bind('<Leave>', lambda event: self.leave())
        self.window.bind('<Escape>', lambda event: self.hide())
        self.window.update_idletasks()
        self.no_activate()

    def no_activate(self):
        if os.name != 'nt':
            self.window.focusmodel('passive')
            return
        import ctypes
        from ctypes import wintypes as W
        user = ctypes.windll.user32
        user.GetAncestor.argtypes = [W.HWND, W.UINT]
        user.GetAncestor.restype = W.HWND
        user.GetWindowLongW.argtypes = [W.HWND, ctypes.c_int]
        user.SetWindowLongW.argtypes = [W.HWND, ctypes.c_int, ctypes.c_long]
        hwnd = user.GetAncestor(self.window.winfo_id(), 2)
        style = user.GetWindowLongW(hwnd, -20)
        user.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x80)

    def cancel_leave(self):
        if self.leave_pending:
            self.root.after_cancel(self.leave_pending)
            self.leave_pending = None

    def blocked(self):
        """Another window (for example the attention inbox) can block hover cards."""
        return False

    def request(self, ident):
        self.cancel_leave()
        if self.hover_suspended or self.blocked() or any(entry.get('drag') for entry in self.entries.values()) or self.pinned or ident == self.ident or ident == self.target:
            return
        self.cancel_request()
        self.target = ident
        self.pending = self.root.after(450, lambda: self.show(ident))

    def cancel_request(self):
        if self.pending:
            self.root.after_cancel(self.pending)
        self.pending = self.target = None

    def leave(self):
        self.cancel_leave()
        self.leave_pending = self.root.after(250, self.check_leave)

    def contains_pointer(self, surface):
        x, y = self.root.winfo_pointerxy()
        return (surface.winfo_ismapped() and
            surface.winfo_rootx() <= x < surface.winfo_rootx() + surface.winfo_width() and
            surface.winfo_rooty() <= y < surface.winfo_rooty() + surface.winfo_height())

    def reconcile_pointer(self):
        """Native moves/resizes do not always deliver Tk crossing events."""
        if self.hover_suspended or self.pinned:
            return
        if self.ident and self.contains_pointer(self.window):
            self.cancel_leave()
            return
        for ident, entry in self.entries.items():
            if self.contains_pointer(entry['window']):
                self.request(ident)
                return
        if (self.ident or self.target) and self.leave_pending is None:
            self.leave()

    def check_leave(self):
        self.leave_pending = None
        if self.pinned:
            return
        surfaces = [self.window]
        owner = self.entries.get(self.ident or self.target)
        if owner:
            surfaces.append(owner['window'])
        for surface in surfaces:
            if self.contains_pointer(surface):
                return
        self.hide()

    def show(self, ident, pinned=False, profile=False):
        self.cancel_request()
        self.cancel_leave()
        if self.hover_suspended and not pinned:
            return
        if ident not in self.entries:
            return
        if not pinned and not self.contains_pointer(self.entries[ident]['window']):
            return
        self.ident, self.pinned = ident, pinned
        self.profile = profile
        self.signature = None
        self.placement_context = self.location = None
        self.refresh()
        self.no_activate()
        self.window.deiconify()
        self.window.lift()
        if self.on_view and not self.profile:
            self.on_view(ident)

    def toggle_pin(self):
        self.pinned = not self.pinned
        self.pin_button.configure(text='Fijada' if self.pinned else 'Fijar')
        if not self.pinned:
            self.leave()

    def popup_menu(self, menu, x, y):
        # Windows tracks the native menu (including cascades) inside tk_popup.
        # Its nested event loop still runs hover timers and pointer reconciliation.
        self.hover_suspended = True
        self.hide()
        try:
            menu.tk_popup(x, y)
        finally:
            try:
                menu.grab_release()
            finally:
                self.hover_suspended = False
        return 'break'  # Do not reopen the same menu via the toplevel event binding.

    def toggle_profile(self):
        # Explicit navigation must survive resize/reflow away from the pointer.
        self.cancel_request()
        self.cancel_leave()
        self.pinned = True
        self.profile = not self.profile
        self.signature = None
        self.refresh()

    def hide(self):
        self.cancel_request()
        self.cancel_leave()
        self.ident, self.pinned = None, False
        self.window.withdraw()

    def toggle_charts(self):
        self.cancel_request()
        self.cancel_leave()
        self.pinned = True
        self.graphical = not self.graphical
        self.signature = None
        self.refresh()

    def activate(self):
        ident = self.ident
        self.hide()
        if ident in self.entries:
            self.open_chat(ident)

    def refresh(self):
        if self.ident is None:
            return
        entry = self.entries.get(self.ident)
        if not entry:
            self.hide()
            return
        chat = dict(entry.get('chat') or {})
        chat['minimized'] = entry.get('minimized')
        chat['unavailable'] = entry.get('unavailable', False)
        chat['observed_at'] = entry.get('observed_at')
        fields = details_text(chat)
        provider = 'Claude' if chat.get('provider') == 'claude' else 'Codex'
        fields.update(project=provider + ' · ' + safe_preview(chat.get('project') or 'CLI', 60),
            title=safe_preview(chat.get('title', 'Sesión de Codex'), 100),
            objective_title='Objetivo' if fields['objective'] else '', activity_title='Actividad observada')
        if not fields['report']:
            fields['report_title'] = ''
        if self.profile:
            fields = {key: fields[key] for key in ('project', 'title', 'state')}
            fields.update(profile_text((chat.get('activity') or {}).get('stats')))
            self.graph_button.configure(text='Cifras' if self.graphical else 'Gráfica')
            self.graph_button.pack(side='left', padx=(0, 8), before=self.terminal_button)
            if self.graphical:
                for key in ('profile_today', 'profile_quality', 'profile_history'):
                    fields.pop(key, None)
            if chat['unavailable']:
                fields['profile_note'] = 'Sin conexión: estadísticas de la última lectura.\n' + fields['profile_note']
        else:
            self.graph_button.pack_forget()
        if self.profile and self.graphical:
            self.chart.canvas.grid(row=self.chart_row, column=0, sticky='ew', pady=(3, 0))
            self.chart.update((chat.get('activity') or {}).get('stats'), entry.get('accent', '#77e4c8'))
        else:
            self.chart.canvas.grid_remove()
        self.profile_button.configure(text='Actividad' if self.profile else 'Perfil · XP')
        signature = tuple(fields.items())
        self.pin_button.configure(text='Fijada' if self.pinned else 'Fijar')
        code = status_code(chat)
        self.labels['state'].configure(fg='#f0bd75' if code in ('unavailable', 'input', 'interrupted')
                                      else '#869bb2' if code == 'unknown' else '#77e4c8')
        evidence = (chat.get('activity') or {}).get('verification') or {}
        self.labels['verification'].configure(fg='#f0bd75' if evidence.get('edits_after_check')
                                              or evidence.get('check_outcome') == 'error' else '#c3d3e5')
        self.labels['project'].configure(fg=entry.get('accent', '#77e4c8'))
        if signature != self.signature:
            self.signature = signature
            for name, label in self.labels.items():
                label.configure(text=fields.get(name, ''))
                if name != 'project':
                    label.grid() if fields.get(name) else label.grid_remove()
        self.window.update_idletasks()
        owner = entry['window']
        from avatar_layout import monitor_work_area
        area = monitor_work_area((owner.winfo_x() + entry['size'][0] // 2,
            owner.winfo_y() + entry['size'][1] // 2))
        obstacles = [(other['window'].winfo_x(), other['window'].winfo_y(), *other['size'])
            for ident, other in self.entries.items() if ident != self.ident and other['window'].winfo_ismapped()]
        anchor = (owner.winfo_x(), owner.winfo_y(), *entry['size'])
        context = (anchor, area, tuple(obstacles))
        location = card_position(anchor, (382, self.window.winfo_reqheight()), area,
            obstacles=obstacles, preferred=self.location if context == self.placement_context else None)
        self.placement_context, self.location = context, location
        self.window.geometry(f'382x{self.window.winfo_reqheight()}{location[0]:+d}{location[1]:+d}')
        if not self.profile and self.window.winfo_ismapped() and self.on_view:
            self.on_view(self.ident)
