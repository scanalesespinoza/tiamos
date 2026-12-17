"""On-demand attention list; all events and persistence belong to the model."""
import tkinter as tk
from tkinter import ttk
import unicodedata

KINDS = (('all', 'Todos los avisos'), ('input', 'Necesita tu respuesta'), ('error', 'Error de herramienta'),
         ('interrupted', 'Turno interrumpido'), ('result', 'Resultado por revisar'))


def fold(text):
    """Case- and accent-insensitive form for searching (``Sesión`` matches ``sesion``)."""
    decomposed = unicodedata.normalize('NFKD', str(text)).casefold()
    return ''.join(character for character in decomposed if not unicodedata.combining(character))


def filter_rows(rows, query='', kind='all'):
    """Rows whose session or reason contains every word of ``query``, of ``kind``."""
    words = fold(query).split()
    result = []
    for row in rows:
        if kind != 'all' and row.get('kind') != kind:
            continue
        text = fold(f"{row.get('session', '')} {row.get('reason', '')}") if words else ''
        if all(word in text for word in words):
            result.append(row)
    return result


def counter_text(shown, total):
    if total == 0:
        return 'Sin avisos'
    if shown == total:
        return f"{total} {'aviso' if total == 1 else 'avisos'}"
    return f'{shown} de {total} avisos'


class AttentionWindow:
    def __init__(self, root, rows, open_session, acknowledge, before_show=lambda: None):
        self.root, self.get_rows = root, rows
        self.open_session, self.acknowledge, self.before_show = open_session, acknowledge, before_show
        self.window = None
        self.rows = {}
        self.all_rows = []
        self.signature = None

    def visible(self):
        return self.window is not None and self.window.state() != 'withdrawn'

    def show(self):
        self.before_show()
        if self.window is None:
            self._build()
        else:
            # Every opening starts unfiltered, so an old search never hides new notices.
            self._clear_filters()
        self.window.deiconify()
        self.window.lift()
        self.refresh()
        (self.tree if self.tree.get_children() else self.search).focus_set()

    def _build(self):
        self.window = tk.Toplevel(self.root)
        self.window.withdraw()
        self.window.title('Necesita tu atención · tiamos')
        self.window.geometry('720x400')
        self.window.minsize(560, 300)
        self.window.attributes('-topmost', True)
        self.window.protocol('WM_DELETE_WINDOW', self.window.withdraw)
        ttk.Label(self.window, text='Necesita tu atención', font=('Segoe UI', 12, 'bold')).pack(anchor='w', padx=14, pady=(12, 4))
        ttk.Label(self.window, text='Revisa los avisos; las solicitudes se responden en su terminal.').pack(anchor='w', padx=14, pady=(0, 8))
        tools = ttk.Frame(self.window)
        tools.pack(fill='x', padx=14, pady=(0, 8))
        ttk.Label(tools, text='Buscar').pack(side='left')
        self.query = tk.StringVar(master=self.window)
        self.search = ttk.Entry(tools, textvariable=self.query, width=28)
        self.search.pack(side='left', padx=(6, 12))
        self.kind_labels = dict(KINDS)
        self.kind_choice = tk.StringVar(master=self.window, value=self.kind_labels['all'])
        self.kind_box = ttk.Combobox(tools, textvariable=self.kind_choice, state='readonly', width=22,
                                     values=[label for _, label in KINDS])
        self.kind_box.pack(side='left')
        self.counter = tk.StringVar(master=self.window)
        ttk.Label(tools, textvariable=self.counter).pack(side='right')
        body = ttk.Frame(self.window)
        body.pack(fill='both', expand=True, padx=14)
        self.tree = ttk.Treeview(body, columns=('session', 'reason', 'age'), show='headings', selectmode='browse')
        for key, label, width in [('session', 'Sesión', 220), ('reason', 'Motivo', 280), ('age', 'Hace', 75)]:
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, minwidth=50)
        scroll = ttk.Scrollbar(body, orient='vertical', command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.tree.pack(fill='both', expand=True)
        self.tree.bind('<<TreeviewSelect>>', lambda _: self._selection())
        self.tree.bind('<Return>', lambda _: self.open_selected())
        self.tree.bind('<Control-Return>', lambda _: self.mark_seen())
        self.tree.bind('<Double-1>', self._double_click)
        self.tree.bind('<Up>', self._from_top)
        # Filtering re-renders the rows already read: it never reads sessions again.
        # Traced only once the list exists, so a prefilled value cannot render early.
        self.query.trace_add('write', lambda *_: self._render())
        self.kind_box.bind('<<ComboboxSelected>>', lambda _: (self._render(), self.tree.focus_set()))
        self.search.bind('<Down>', self._to_list)
        self.search.bind('<Return>', self._to_list)
        for sequence in ('<Control-f>', '<Control-F>', '<Command-f>'):
            try:
                self.window.bind(sequence, lambda _: self._focus_search())
            except tk.TclError:
                pass  # <Command-*> exists only on macOS
        self.window.bind('<Escape>', self._escape)
        self.window.bind('<Control-Return>', lambda _: self.mark_seen())
        self.message = tk.StringVar()
        # Footer and message are packed at the bottom before the list, so a small
        # window shrinks the list instead of hiding the buttons.
        footer = ttk.Frame(self.window)
        footer.pack(side='bottom', fill='x', padx=14, pady=(0, 12), before=body)
        ttk.Label(self.window, textvariable=self.message, wraplength=680).pack(
            side='bottom', fill='x', padx=14, pady=8, before=body)
        self.seen_button = ttk.Button(footer, text='Marcar visto', command=self.mark_seen)
        self.seen_button.pack(side='left')
        self.open_button = ttk.Button(footer, text='Ir a la sesión', command=self.open_selected)
        self.open_button.pack(side='right')

    def kind(self):
        return next((key for key, label in KINDS if label == self.kind_choice.get()), 'all')

    def _focus_search(self):
        self.search.focus_set()
        self.search.select_range(0, 'end')
        return 'break'

    def _to_list(self, _event=None):
        children = self.tree.get_children()
        if children:
            target = (self.tree.selection() or children)[0]
            self.tree.selection_set(target)
            self.tree.focus(target)
            self.tree.focus_set()
        return 'break'

    def _from_top(self, _event=None):
        children = self.tree.get_children()
        if not children or self.tree.selection() in ((), (children[0],)):
            return self._focus_search()
        return None

    def filtered(self):
        return bool(self.query.get().strip()) or self.kind() != 'all'

    def _clear_filters(self):
        self.kind_choice.set(self.kind_labels['all'])
        self.query.set('')  # renders through the trace
        self._render()

    def _escape(self, _event=None):
        """Esc anywhere: first remove the search and the type filter, then close."""
        if self.filtered():
            self._clear_filters()
            self.search.focus_set()
            return 'break'
        self.window.withdraw()
        return 'break'

    _escape_search = _escape

    def refresh(self):
        if not self.visible():
            return
        rows = self.get_rows()
        signature = tuple(tuple(row.items()) for row in rows)
        if signature == self.signature:
            return
        self.signature = signature
        self.all_rows = rows
        self._render()

    def _render(self):
        if self.window is None or not hasattr(self, 'tree'):
            return
        rows = filter_rows(self.all_rows, self.query.get(), self.kind())
        self.counter.set(counter_text(len(rows), len(self.all_rows)))
        selected = self.tree.selection()
        self.rows = {row['key']: row for row in rows}
        for key in self.tree.get_children():
            if key not in self.rows:
                self.tree.delete(key)
        for index, row in enumerate(rows):
            values = (row['session'], row['reason'], row['age'])
            if self.tree.exists(row['key']):
                if tuple(self.tree.item(row['key'], 'values')) != values:
                    self.tree.item(row['key'], values=values)
            else:
                self.tree.insert('', index, iid=row['key'], values=values)
            self.tree.move(row['key'], '', index)
        target = selected[0] if selected and selected[0] in self.rows else next(iter(self.rows), None)
        if target:
            self.tree.selection_set(target)
            self.tree.focus(target)
        self._selection()

    def selected(self):
        selection = self.tree.selection()
        return self.rows.get(selection[0]) if selection else None

    def _selection(self):
        row = self.selected()
        self.open_button.configure(state='normal' if row and row['available'] else 'disabled')
        self.seen_button.configure(state='normal' if row and row['kind'] != 'input' else 'disabled')
        if not self.all_rows:
            message = 'No hay avisos pendientes.'
        elif not self.rows:
            total = len(self.all_rows)
            message = (f"Ningún aviso coincide con la búsqueda o el filtro. Hay {total} "
                       f"{'aviso pendiente' if total == 1 else 'avisos pendientes'} en total; "
                       "Esc quita la búsqueda y el filtro.")
        elif row and row['kind'] == 'input':
            message = 'Esta solicitud sigue pendiente. Responde en la terminal; verla no la resuelve.'
        elif row and row['stale']:
            message = 'Aviso conservado; la sesión no está disponible. Puedes marcarlo como visto.'
        else:
            message = 'Enter: ir a la sesión · Ctrl+Enter: marcar visto · Ctrl+F: buscar · Esc: cerrar'
        self.message.set(message)

    def _double_click(self, event):
        key = self.tree.identify_row(event.y)
        if key:
            self.tree.selection_set(key)
            self.open_selected()
        return 'break'

    def open_selected(self):
        row = self.selected()
        # Session discovery may have changed since the last visible refresh.
        current = next((item for item in self.get_rows() if row and item['key'] == row['key']), None)
        if current and current['available']:
            self.open_session(row['id'])
        else:
            self.refresh()
        return 'break'

    def mark_seen(self):
        row = self.selected()
        if row and row['kind'] != 'input':
            self.acknowledge(row)
            self.refresh()
        return 'break'
