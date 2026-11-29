"""Exercise real GNOME/Wayland windows on a private bus and virtual monitor.

Run as a desktop user with GNOME Shell, GNOME Terminal, dbus-run-session,
PyGObject, pyatspi, Tk and Pillow installed. No real agent/model is launched.
The test never injects input into the user's session or changes its settings.
"""
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def until(check, message, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(.15)
    raise AssertionError(message)


def inside(folder):
    from gi.repository import Gio, GLib
    from linux_desktop import DesktopBridge, LinuxWindows, bridge
    from linux_tabs import tabs, select_tab, window_tabs
    from window_focus import dock_position
    folder = Path(folder)
    log = (folder/'desktop.log').open('w')
    processes = []
    monitor_started = False
    def spawn(command):
        process = subprocess.Popen(command, stdout=log, stderr=log)
        processes.append(process)
        return process
    def run(command):
        return subprocess.run(command, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
    app = [sys.executable, str(ROOT/'tiamos.py')]
    connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    def call(dest, path, iface, method, signature=None, values=()):
        return connection.call_sync(dest, path, iface, method,
            GLib.Variant(signature, values) if signature else None, None, 0, 2000, None).unpack()
    try:
        run(['gsettings', 'set', 'org.gnome.shell', 'enabled-extensions', "['agentlings@agentlings.local']"])
        # Start accessibility helpers explicitly on the private bus. Some distro
        # D-Bus activation policies only support the normal systemd user bus.
        spawn(['/usr/libexec/at-spi-bus-launcher', '--launch-immediately'])
        until(lambda: connection.get_unique_name(), 'No test bus')
        time.sleep(.3)
        spawn(['/usr/libexec/at-spi2-registryd'])
        shell = spawn(['gnome-shell', '--headless', '--wayland', '--virtual-monitor', '1280x900',
                       '--wayland-display', 'tiamos-test'])
        desktop = bridge()
        until(lambda: desktop.refresh(force=True).get('version') == 1, 'GNOME bridge did not load')
        assert shell.poll() is None
        os.environ['WAYLAND_DISPLAY'] = 'tiamos-test'
        os.environ['GDK_BACKEND'] = 'wayland'
        # Tk uses the private compositor's XWayland server, not the host display.
        match = until(lambda: re.search(r'Using public X11 display (:\d+)', (folder/'desktop.log').read_text()),
                      'No test XWayland display')
        os.environ['DISPLAY'] = match.group(1)
        auth = until(lambda: next((folder/'runtime').glob('.mutter-Xwaylandauth.*'), None), 'No test Xauthority')
        os.environ['XAUTHORITY'] = str(auth)
        spawn(['/usr/libexec/gnome-terminal-server'])
        until(lambda: call('org.freedesktop.DBus', '/org/freedesktop/DBus',
            'org.freedesktop.DBus', 'NameHasOwner', '(s)', ('org.gnome.Terminal',))[0], 'Terminal server did not start')
        run(['gnome-terminal', '--window', '--title=tiamos smoke A', '--command=sleep 180',
             '--tab', '--title=tiamos smoke B', '--command=sleep 180'])
        native = LinuxWindows()
        window = until(lambda: next(iter(native.all_terminal_windows()), None), 'No terminal window')
        records = until(lambda: (rows if len(rows := window_tabs(native.inspect(window.hwnd), tabs(force=True))) == 2 else None),
                        'Expected two real accessible tabs')
        assert {row['title'] for row in records} == {'tiamos smoke A', 'tiamos smoke B'}
        for record in records:
            select_tab(dict(hwnd=window.hwnd, window_pid=window.pid, tab_id=record['id']))
            until(lambda: desktop.refresh(force=True).get('foreground') == window.hwnd, 'Terminal did not focus')
            until(lambda: any(t['id'] == record['id'] and t['selected'] for t in tabs(force=True)), 'Wrong tab selected')
        # Native synthetic input is confined to this private compositor session.
        remote = 'org.gnome.Mutter.RemoteDesktop'
        session = call(remote, '/org/gnome/Mutter/RemoteDesktop', remote, 'CreateSession')[0]
        iface = remote + '.Session'
        call(remote, session, iface, 'Start')
        def keys(symbols):
            for symbol in symbols:
                call(remote, session, iface, 'NotifyKeyboardKeysym', '(ub)', (symbol, True))
                time.sleep(.04)
            for symbol in reversed(symbols):
                call(remote, session, iface, 'NotifyKeyboardKeysym', '(ub)', (symbol, False))
                time.sleep(.04)
        # Super+H minimizes an actual Wayland terminal, Activate restores it.
        keys([0xffeb, ord('h')])
        until(lambda: (desktop.refresh(force=True), native.inspect(window.hwnd).minimized)[1], 'Minimize not observed')
        assert native.activate(window)
        until(lambda: (desktop.refresh(force=True), not native.inspect(window.hwnd).minimized)[1], 'Restore failed')
        # Start a real monitor with two synthetic sessions and actual terminal bindings.
        codex, state = folder/'codex', folder/'state'
        codex.mkdir(); state.mkdir(); (state/'cli-sessions').mkdir()
        stamp = dt.datetime.now(dt.timezone.utc)
        connection_db = sqlite3.connect(codex/'state_5.sqlite')
        connection_db.execute('CREATE TABLE threads (id,title,cwd,rollout_path,source,archived,updated_at,attached_thread_parent_id)')
        identities = []
        for index, record in enumerate(records):
            ident = f'11111111-2222-4333-8444-{index:012d}'
            identities.append(ident)
            trace = codex/f'{ident}.jsonl'
            trace.write_text(json.dumps({'timestamp': stamp.isoformat(), 'type': 'event_msg',
                'payload': {'type': 'task_started', 'turn_id': 'local-smoke'}})+'\n')
            connection_db.execute('INSERT INTO threads VALUES (?,?,?,?,?,0,?,NULL)',
                (ident, record['title'], str(folder), str(trace), 'cli', stamp.timestamp()))
            (state/'cli-sessions'/f'{ident}.json').write_text(json.dumps({'id': ident, 'running': True,
                'heartbeat': time.time()+120, 'started_at': stamp.timestamp(), 'kind': 'tab',
                'hwnd': window.hwnd, 'window_pid': window.pid, 'tab_id': record['id'], 'selected': record['selected']}))
        connection_db.commit(); connection_db.close()
        os.environ.update(CODEX_HOME=str(codex), CLAUDE_CONFIG_DIR=str(folder/'claude'), TIAMOS_STATE_DIR=str(state))
        # Occupy one real accelerator on this isolated compositor before the
        # monitor starts. The test bus has no settings daemon; claim its name
        # solely to use Shell's restricted accelerator API on that private bus.
        assert call('org.freedesktop.DBus', '/org/freedesktop/DBus', 'org.freedesktop.DBus',
                    'RequestName', '(su)', ('org.gnome.SettingsDaemon.MediaKeys', 4))[0] == 1
        blocker = call('org.gnome.Shell', '/org/gnome/Shell', 'org.gnome.Shell',
                       'GrabAccelerator', '(suu)', ('<Control><Alt>Page_Down', 1, 0))[0]
        assert blocker, 'Could not reserve the test accelerator'
        run([*app, 'on'])
        monitor_started = True
        def status():
            return json.loads(run([*app, 'status']).stdout)
        blocked = until(lambda: (s if (s := status()).get('chats') == 2 and s.get('hotkey_error') else None),
                        'Monitor did not report the real shortcut conflict')
        # Groups are independent: the blocked placement pair never takes the
        # visibility and observatory shortcuts down with it.
        assert set(blocked['hotkeys']) == {'toggle_visibility', 'observatory'}, blocked['hotkeys']
        time.sleep(3.2)
        assert 'cycle_next' not in status()['hotkeys'], 'Monitor stole an occupied shortcut'
        assert call('org.gnome.Shell', '/org/gnome/Shell', 'org.gnome.Shell',
                    'UngrabAccelerator', '(u)', (blocker,))[0]
        data = until(lambda: (s if (s := status()).get('chats') == 2 and len(s.get('hotkeys', {})) == 4 else None),
                     'Monitor did not recover shortcuts after the conflict cleared')
        assert data['pid'] == blocked['pid'], 'Shortcut recovery restarted the monitor'
        # A finished turn moves its companion behind a divider, after the active group.
        with (codex/f'{identities[1]}.jsonl').open('a') as stream:
            stream.write(json.dumps({'timestamp': dt.datetime.now(dt.timezone.utc).isoformat(), 'type': 'event_msg',
                'payload': {'type': 'task_complete', 'turn_id': 'local-smoke'}})+'\n')
        grouped = until(lambda: (s if (s := status())['groups']['inactive'] == [identities[1]]
                                 and s['groups']['divider'] else None), 'Finished session was not grouped')
        assert grouped['groups']['active'] == [identities[0]]
        assert grouped['windows'][identities[0]][0] < grouped['windows'][identities[1]][0], 'Active group is not first'
        assert not data['hotkey_error']
        assert data['capabilities']['desktop_mode'] == 'gnome'
        for index, record in enumerate(records):
            select_tab(dict(hwnd=window.hwnd, window_pid=window.pid, tab_id=record['id']))
            until(lambda: status().get('selected') == identities[index], 'Avatar selection did not follow the tab')
            data = status()
            assert data['sizes'][identities[index]] == [178, 152]
            assert data['sizes'][identities[1-index]] == [89, 76]
        # Use the advertised bindings after automatic conflict recovery.
        keysyms = {'Super': 0xffeb, 'Ctrl': 0xffe3, 'Alt': 0xffe9, 'Shift': 0xffe1,
                   'Page_Up': 0xff55, 'Page_Down': 0xff56, 'Enter': 0xff0d, 'F': ord('f')}
        def shortcut(action):
            keys([keysyms[part] for part in data['hotkeys'][action].split('+')])
        assert data['hotkeys'] == {'cycle_next': 'Ctrl+Alt+Page_Down', 'cycle_previous': 'Ctrl+Alt+Page_Up',
                                   'toggle_visibility': 'Ctrl+Alt+Enter', 'observatory': 'Ctrl+Alt+F'}
        for action, modes in [('cycle_next', ('left', 'bottom', 'right', 'top')),
                              ('cycle_previous', ('right', 'bottom', 'left', 'top'))]:
            for mode in modes:
                shortcut(action)
                until(lambda: status().get('layout') == mode, 'Placement cycle failed: '+mode)
                if mode == 'bottom':
                    placed = status()
                    bottom = placed['layout_area'][3]
                    assert all(placed['windows'][ident][1]+placed['sizes'][ident][1] == bottom-12
                               for ident in identities), 'Bottom layout is not aligned with work area'
        # The observatory replaces the floating avatars while it is open.
        shortcut('observatory')
        shown = until(lambda: (s if (s := status())['observatory']['visible'] else None), 'Observatory did not open')
        until(lambda: not any(status()['visible'].values()), 'Floating avatars stayed above the observatory')
        assert shown['observatory']['fullscreen'] and shown['observatory']['selected'] in identities
        if os.environ.get('TIAMOS_SMOKE_SCREENSHOT') and shutil.which('import') and shutil.which('xwininfo'):
            # Optional visual evidence. Rootless XWayland has no readable root
            # window, so capture the observatory's own X window.
            time.sleep(1.5)
            tree = run(['xwininfo', '-root', '-tree']).stdout
            found = re.search(r'(0x[0-9a-f]+) "tiamos · Observatorio de agentes"', tree)
            if found:
                run(['import', '-window', found.group(1), os.environ['TIAMOS_SMOKE_SCREENSHOT']])
        shortcut('observatory')
        until(lambda: not status()['observatory']['visible'], 'Observatory did not close')
        until(lambda: all(status()['visible'].values()), 'Avatars did not return after the observatory')
        shortcut('toggle_visibility')
        until(lambda: status()['hidden'] and not any(status()['visible'].values()), 'Visibility shortcut did not hide')
        shortcut('toggle_visibility')
        until(lambda: not status()['hidden'] and all(status()['visible'].values()), 'Visibility shortcut did not show')
        # Double-click the active avatar with XTest on the isolated XWayland display.
        import ctypes
        x11, xtst = ctypes.CDLL('libX11.so.6'), ctypes.CDLL('libXtst.so.6')
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XFlush.argtypes = [ctypes.c_void_p]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        xtst.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        display = x11.XOpenDisplay(None)
        assert display
        try:
            data = status()
            active = data['selected']
            x, y = data['windows'][active]
            xtst.XTestFakeMotionEvent(display, -1, x+40, y+50, 0)
            for _ in range(2):
                xtst.XTestFakeButtonEvent(display, 1, 1, 0)
                xtst.XTestFakeButtonEvent(display, 1, 0, 0)
                x11.XFlush(display)
                time.sleep(.08)
        finally:
            x11.XCloseDisplay(display)
        data = until(lambda: (s if (s := status()).get('docked', {}).get(active) else None), 'Double-click did not dock avatar')
        desktop.refresh(force=True)
        expected = dock_position(native.inspect(window.hwnd).client)
        assert data['windows'][active] == list(expected), (data['windows'][active], expected)
        # Real GNOME maximization changes the geometry observed by the avatar.
        keys([0xffe9, 0xffc7])  # Alt+F10
        previous = expected
        until(lambda: (desktop.refresh(force=True), dock_position(native.inspect(window.hwnd).client) != previous)[1],
              'Window geometry did not change')
        until(lambda: status()['windows'][active] == list(dock_position(native.inspect(window.hwnd).client)),
              'Avatar did not follow window geometry')
        run(['gsettings', 'set', 'org.gnome.shell', 'enabled-extensions', '[]'])
        until(lambda: status().get('capabilities', {}).get('desktop_mode') == 'portable-beta',
              'Unavailable extension left stale capability claims')
        run(['gsettings', 'set', 'org.gnome.shell', 'enabled-extensions', "['agentlings@agentlings.local']"])
        until(lambda: status().get('capabilities', {}).get('desktop_mode') == 'gnome' and len(status().get('hotkeys', {})) == 4,
              'Monitor did not recover its desktop integration')
        run([*app, 'off'])
        owner = DesktopBridge(); owner.want_shortcuts = True
        assert len(owner.refresh(force=True)['labels']) == 4, 'Shortcuts not released on shutdown'
        owner.close()
        crash = subprocess.Popen([sys.executable, '-c',
            'import time; from linux_desktop import DesktopBridge; b=DesktopBridge(); '
            'b.want_shortcuts=True; print(len(b.refresh(force=True)["labels"]), flush=True); time.sleep(60)'],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=log, text=True)
        processes.append(crash)
        assert crash.stdout.readline().strip() == '4'
        crash.kill(); crash.wait(timeout=5); crash.stdout.close()
        replacement = DesktopBridge(); replacement.want_shortcuts = True
        until(lambda: len(replacement.refresh(force=True).get('labels', {})) == 4, 'Crash left shortcut reservations')
        replacement.close()
        call(remote, session, iface, 'Stop')
        print(json.dumps({'gnome_wayland': True, 'exact_tabs': True, 'focus_sizing': True,
            'minimize_restore': True, 'docking': True, 'follow_geometry': True,
            'global_shortcuts': True, 'shortcut_conflict_recovery': True,
            'visibility_shortcut': True, 'observatory': True, 'activity_groups': True,
            'shortcut_cleanup': True, 'crash_cleanup': True, 'reconnection': True}))
    finally:
        try:
            if monitor_started:
                run([*app, 'off'])
        except Exception:
            pass
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill(); process.wait()
        log.close()


def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--inside':
        # Never permit a direct invocation to inject input into the user's bus.
        folder = Path(sys.argv[2])
        assert os.environ.get('XDG_RUNTIME_DIR') == str(folder/'runtime')
        assert os.environ.get('TIAMOS_PRIVATE_DESKTOP_TEST') == str(folder)
        inside(folder)
        return
    if os.getuid() == 0:
        raise SystemExit('Run as a desktop user, not root.')
    with tempfile.TemporaryDirectory(prefix='tiamos-desktop-test-') as tmp:
        folder = Path(tmp)
        for name in ('runtime', 'config', 'share'):
            (folder/name).mkdir(mode=0o700)
        shutil.copytree(ROOT/'linux/gnome-extension', folder/'share/gnome-shell/extensions/agentlings@agentlings.local')
        env = os.environ.copy()
        for name in ('DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS', 'AT_SPI_BUS_ADDRESS',
                     'TIAMOS_DISABLE_DISCOVERY', 'CODEX_FLOAT_DISABLE_DISCOVERY'):
            env.pop(name, None)
        env.update(XDG_RUNTIME_DIR=str(folder/'runtime'), XDG_CONFIG_HOME=str(folder/'config'),
            XDG_DATA_HOME=str(folder/'share'), GSETTINGS_BACKEND='keyfile', TIAMOS_DISABLE_ELEVATED_OBSERVER='1',
            XDG_CURRENT_DESKTOP='GNOME', LIBGL_ALWAYS_SOFTWARE='1', TIAMOS_PRIVATE_DESKTOP_TEST=str(folder))
        # No automatic service directories: tests must not start the operator's
        # online accounts, keyring, FUSE mounts or other desktop services.
        config = folder/'bus.conf'
        config.write_text('<busconfig><type>session</type><listen>unix:tmpdir=' + str(folder/'runtime') +
            '</listen><auth>EXTERNAL</auth><policy context="default"><allow own="*"/>'
            '<allow send_destination="*"/><allow receive_sender="*"/></policy></busconfig>')
        result = subprocess.run(['dbus-run-session', '--config-file', str(config), '--', sys.executable,
            __file__, '--inside', str(folder)], env=env, capture_output=True, text=True)
        if result.returncode:
            print(result.stderr[-4000:])
            print((folder/'desktop.log').read_text()[-3000:])
            raise SystemExit(result.returncode)
        print(result.stdout.strip())


if __name__ == '__main__':
    main()
