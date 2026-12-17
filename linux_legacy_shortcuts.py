"""Live-session compatibility for the already loaded v1 GNOME extension.

GNOME cannot reload an imported extension. Its standard custom shortcuts send
only tiamos action signals until the current extension is loaded at the next
desktop login: all actions for v1, and the visibility and observatory actions
for v2, which grabs the placement keys natively. Only our own named settings
are changed; close removes them, and startup cleans up
reservations left by a crashed monitor before native v2 grabs the same keys.
"""
import shlex
import shutil

ACTIONS = {'cycle_next': 'Page_Down', 'cycle_previous': 'Page_Up',
           'toggle_visibility': 'Return', 'observatory': 'f'}
LABELS = {'Return': 'Enter', 'f': 'F'}
SCHEMA = 'org.gnome.settings-daemon.plugins.media-keys'
PREFIX = '/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/agentlings-'
INTERFACE = 'org.agentlings.Placement'
OBJECT = '/org/agentlings/Placement'


def clear_owned():
    from gi.repository import Gio
    if Gio.SettingsSchemaSource.get_default().lookup(SCHEMA, True) is None:
        return
    parent = Gio.Settings.new(SCHEMA)
    paths = list(parent.get_strv('custom-keybindings'))
    for action in ACTIONS:
        path = PREFIX + action + '/'
        setting = Gio.Settings.new_with_path(SCHEMA+'.custom-keybinding', path)
        if setting.get_string('name') in ('tiamos '+action, 'Agentlings '+action):
            paths = [p for p in paths if p != path]
            for key in ('binding', 'command', 'name'): setting.reset(key)
    parent.set_strv('custom-keybindings', paths)
    Gio.Settings.sync()


KEYBINDING_SCHEMAS = ('org.gnome.desktop.wm.keybindings', 'org.gnome.shell.keybindings',
                      'org.gnome.mutter.keybindings', 'org.gnome.mutter.wayland.keybindings', SCHEMA)


def normalize(accelerator):
    """Comparable form of a GSettings accelerator such as ``<Primary><Alt>F``."""
    accelerator = str(accelerator).strip().lower()
    modifiers = set()
    while accelerator.startswith('<') and '>' in accelerator:
        modifier, accelerator = accelerator[1:accelerator.index('>')], accelerator[accelerator.index('>') + 1:]
        modifiers.add({'ctrl': 'control', 'primary': 'control', 'control_l': 'control', 'alt_l': 'alt',
                       'mod1': 'alt'}.get(modifier, modifier))
    return tuple(sorted(modifiers)), accelerator


def bound_elsewhere(accelerator, own_paths=()):
    """Whether another GNOME binding already uses ``accelerator`` (best effort)."""
    from gi.repository import Gio
    wanted = normalize(accelerator)
    source = Gio.SettingsSchemaSource.get_default()
    for schema_id in KEYBINDING_SCHEMAS:
        schema = source.lookup(schema_id, True)
        if schema is None:
            continue
        settings = Gio.Settings.new(schema_id)
        for key in schema.list_keys():
            value = settings.get_value(key)
            values = value.unpack() if value.get_type_string() in ('as', 's') else []
            for binding in ([values] if isinstance(values, str) else values):
                if binding and normalize(binding) == wanted:
                    return True
    if source.lookup(SCHEMA, True) is not None:
        for path in Gio.Settings.new(SCHEMA).get_strv('custom-keybindings'):
            if path in own_paths:
                continue
            custom = Gio.Settings.new_with_path(SCHEMA + '.custom-keybinding', path)
            if normalize(custom.get_string('binding')) == wanted:
                return True
    return False


class LegacyShortcuts:
    def __init__(self, connection, events, actions=None):
        from gi.repository import Gio
        actions = dict(ACTIONS if actions is None else actions)
        self.connection = connection
        self.subscription = 0
        self.labels = {}
        self.error = None
        executable = shutil.which('gdbus')
        if not executable: raise RuntimeError('No se encuentra gdbus para activar los atajos de GNOME.')
        def signal(_connection, _sender, _path, _interface, _signal, parameters):
            values = parameters.unpack()
            if len(values) == 1 and values[0] in actions:
                events.put(values[0])
        self.subscription = connection.signal_subscribe(None, INTERFACE, 'Cycle', OBJECT,
            None, Gio.DBusSignalFlags.NONE, signal)
        try:
            parent = Gio.Settings.new(SCHEMA)
            paths = list(parent.get_strv('custom-keybindings'))
            own = {PREFIX + action + '/' for action in ACTIONS}
            busy = []
            for action, key in actions.items():
                path = PREFIX+action+'/'
                if bound_elsewhere('<Control><Alt>' + key, own):
                    # GNOME would ignore a duplicate silently; do not advertise it.
                    busy.append('Ctrl+Alt+' + LABELS.get(key, key))
                    continue
                setting = Gio.Settings.new_with_path(SCHEMA+'.custom-keybinding', path)
                if setting.get_string('name') not in ('', 'tiamos '+action, 'Agentlings '+action):
                    raise RuntimeError('La ruta de atajos de tiamos pertenece a otra configuración.')
                command = shlex.join([executable, 'emit', '--session', '--object-path', OBJECT,
                    '--signal', INTERFACE+'.Cycle', "'"+action+"'"])
                for name, value in [('name', 'tiamos '+action), ('command', command),
                                    ('binding', '<Control><Alt>'+key)]:
                    if not setting.set_string(name, value):
                        raise RuntimeError('GNOME no permitió configurar los atajos de tiamos.')
                if path not in paths: paths.append(path)
                self.labels[action] = 'Ctrl+Alt+'+LABELS.get(key, key)
            if not parent.set_strv('custom-keybindings', paths):
                raise RuntimeError('GNOME no permitió activar los atajos de tiamos.')
            Gio.Settings.sync()
            if busy:
                self.error = f"Atajos ocupados en GNOME ({', '.join(busy)}); utiliza el menú de tiamos."
            
        except Exception:
            self.close()
            raise

    def poll(self):
        from gi.repository import GLib
        context = GLib.MainContext.default()
        for _ in range(16):
            if not context.pending(): break
            context.iteration(False)

    def close(self):
        clear_owned()
        if self.subscription:
            self.connection.signal_unsubscribe(self.subscription)
            self.subscription = 0
        self.labels = {}
