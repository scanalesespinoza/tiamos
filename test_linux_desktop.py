import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from linux_desktop import DesktopBridge, LinuxWindows, work_area
from linux_tabs import match_terminal, window_tabs, tabs
from window_focus import Window


def window(ident=1, title='project', pid=40):
    return Window(ident, pid, 'org.gnome.Terminal.desktop', title, (10, 20, 900, 700), True, False)


def tab(ident='tab-a', frame='frame-a', title='project', selected=True):
    return dict(id=ident, pid=40, frame=frame, window_title='project', title=title, selected=selected)


class LinuxDesktopTests(unittest.TestCase):
    def test_unavailable_accessibility_bus_never_enters_native_desktop_reader(self):
        try:
            from gi.repository import Gio
            import pyatspi
        except ImportError:
            self.skipTest('Optional system accessibility modules')
        with patch.object(Gio, 'bus_get_sync', side_effect=RuntimeError('No accessibility bus')), \
             patch.object(pyatspi.Registry, 'getDesktop') as desktop:
            self.assertEqual(tabs(force=True), [])
            desktop.assert_not_called()

    def test_disconnected_compositor_clears_stale_focus_and_shortcuts(self):
        bridge = DesktopBridge()
        bridge.data = {'foreground': 42}
        bridge.labels = {'top': 'Ctrl+Alt+Up'}
        bridge.available = bridge.attached = True
        with patch.object(bridge, 'call', side_effect=RuntimeError('gone')):
            self.assertEqual(bridge.refresh(force=True), {})
        self.assertFalse(bridge.available)
        self.assertFalse(bridge.attached)
        self.assertEqual(bridge.labels, {})

    def test_reconnect_attaches_once_and_delivers_only_known_events(self):
        bridge = DesktopBridge()
        bridge.want_shortcuts = True
        replies = [(json.dumps({'version': 1, 'events': ['cycle_next', 'cycle_previous', 'arbitrary']}),),
                   (json.dumps({'labels': {'cycle_next': 'Ctrl+Alt+Page_Down', 'cycle_previous': 'Ctrl+Alt+Page_Up'},
                                'error': None}),),
                   (json.dumps({'version': 1, 'events': [], 'labels': {'cycle_next': 'Ctrl+Alt+Page_Down',
                                                                      'cycle_previous': 'Ctrl+Alt+Page_Up'}}),)]
        with patch.object(bridge, 'call', side_effect=replies) as call:
            bridge.refresh(force=True)
            bridge.refresh(force=True)
        self.assertEqual([c.args[0] for c in call.call_args_list], ['Snapshot', 'Attach', 'Snapshot'])
        self.assertEqual(bridge.events.get_nowait(), 'cycle_next')
        self.assertEqual(bridge.events.get_nowait(), 'cycle_previous')
        self.assertTrue(bridge.events.empty())

    def test_activation_revalidates_process_identity(self):
        desktop = SimpleNamespace(refresh=Mock(), call=Mock(return_value=(True,)))
        native = LinuxWindows()
        with patch('linux_desktop.bridge', return_value=desktop), patch.object(native, 'inspect', return_value=window(pid=41)):
            self.assertFalse(native.activate(window()))
        desktop.call.assert_not_called()

    def test_transient_shortcut_conflict_recovers_without_monitor_restart(self):
        bridge = DesktopBridge()
        bridge.want_shortcuts = True
        labels = {'cycle_next': 'Ctrl+Alt+Page_Down', 'cycle_previous': 'Ctrl+Alt+Page_Up'}
        attempts = []
        def call(method):
            if method == 'Attach':
                attempts.append(method)
                return (json.dumps({'labels': labels if len(attempts) > 1 else {},
                                    'error': None if len(attempts) > 1 else 'occupied'}),)
            return (json.dumps({'version': 1, 'labels': labels if len(attempts) > 1 else {},
                                'error': None if len(attempts) > 1 else 'occupied',
                                'events': ['cycle_next'] if len(attempts) == 1 else []}),)
        with patch.object(bridge, 'call', side_effect=call), patch('linux_desktop.time.monotonic') as clock:
            clock.return_value = 10
            bridge.refresh(force=True)
            self.assertTrue(bridge.available)
            self.assertEqual(bridge.error, 'occupied')
            for instant in (10.1, 11, 12.9):
                clock.return_value = instant
                bridge.refresh(force=True)
            self.assertEqual(len(attempts), 1)
            clock.return_value = 13
            bridge.refresh(force=True)
            self.assertEqual(bridge.labels, labels)
            self.assertIsNone(bridge.error)
            self.assertEqual(bridge.events.qsize(), 4)
            clock.return_value = 30
            bridge.refresh(force=True)
            self.assertEqual(len(attempts), 2)

    def test_occupied_shortcuts_keep_error_and_disabled_discovery_never_attaches(self):
        bridge = DesktopBridge()
        bridge.want_shortcuts = True
        def call(method):
            return (json.dumps({'version': 1, 'labels': {}, 'error': 'occupied'}),)
        with patch.object(bridge, 'call', side_effect=call) as calls, \
             patch('linux_desktop.time.monotonic') as clock:
            # A permanent conflict backs off (3, 6, 12 s ...) instead of re-grabbing every 3 s.
            for instant in (0, 3, 6, 9, 15, 21):
                clock.return_value = instant
                bridge.refresh(force=True)
                self.assertEqual(bridge.labels, {})
                self.assertEqual(bridge.error, 'occupied')
            self.assertEqual(sum(c.args[0] == 'Attach' for c in calls.call_args_list), 4)
            bridge.want_shortcuts = False
            calls.reset_mock()
            clock.return_value = 100
            bridge.refresh(force=True)
            self.assertEqual([c.args[0] for c in calls.call_args_list], ['Snapshot'])

    def test_partial_groups_retry_only_missing_actions_and_deliver_new_events(self):
        bridge = DesktopBridge()
        bridge.want_shortcuts = True
        actions = ['cycle_next', 'cycle_previous', 'toggle_visibility', 'observatory']
        partial = {'cycle_next': 'Ctrl+Alt+Page_Down', 'cycle_previous': 'Ctrl+Alt+Page_Up',
                   'toggle_visibility': 'Ctrl+Alt+Enter'}
        full = dict(partial, observatory='Ctrl+Alt+F')
        attempts = []
        def call(method):
            if method == 'Attach':
                attempts.append(method)
                labels = partial if len(attempts) == 1 else full
                return (json.dumps({'labels': labels, 'error': None if labels is full else 'busy', 'actions': actions}),)
            labels = partial if len(attempts) == 1 else full
            return (json.dumps({'version': 1, 'labels': labels, 'events': ['observatory', 'toggle_visibility']}),)
        with patch.object(bridge, 'call', side_effect=call), patch('linux_desktop.time.monotonic') as clock:
            clock.return_value = 0
            bridge.refresh(force=True)
            self.assertEqual(bridge.labels, partial)
            clock.return_value = 1
            bridge.refresh(force=True)
            self.assertEqual(len(attempts), 1)
            clock.return_value = 3
            bridge.refresh(force=True)
            self.assertEqual(bridge.labels, full)
            clock.return_value = 10
            bridge.refresh(force=True)
            self.assertEqual(len(attempts), 2, 'A complete set of shortcuts must not be re-grabbed')
        delivered = [bridge.events.get_nowait() for _ in range(bridge.events.qsize())]
        self.assertEqual(set(delivered), {'observatory', 'toggle_visibility'})

    def test_loaded_v2_extension_gets_new_actions_through_named_shortcuts(self):
        from linux_desktop import LinuxHotkeys
        fake = DesktopBridge()
        def refresh(force=False):
            fake.attached, fake.actions = True, None
            fake.labels = {'cycle_next': 'Ctrl+Alt+Page_Down', 'cycle_previous': 'Ctrl+Alt+Page_Up'}
        legacy = Mock(labels={'toggle_visibility': 'Ctrl+Alt+Enter', 'observatory': 'Ctrl+Alt+F'})
        with patch('linux_desktop.bridge', return_value=fake), patch.object(fake, 'refresh', side_effect=refresh), \
             patch('platform_runtime.discovery_enabled', return_value=True), \
             patch('linux_legacy_shortcuts.clear_owned'), \
             patch('linux_legacy_shortcuts.LegacyShortcuts', return_value=legacy) as factory:
            hotkeys = LinuxHotkeys()
        self.assertEqual(factory.call_args.args[2], {'toggle_visibility': 'Return', 'observatory': 'f'})
        self.assertEqual(set(hotkeys.labels), {'cycle_next', 'cycle_previous', 'toggle_visibility', 'observatory'})

    def test_idle_desktop_is_polled_slowly_and_changes_quickly(self):
        bridge = DesktopBridge()
        state = {'foreground': 1}
        def call(method):
            return (json.dumps({'version': 1, 'foreground': state['foreground'], 'pointer': [0, 0],
                                'windows': [], 'events': []}),)
        with patch.object(bridge, 'call', side_effect=call), patch('linux_desktop.time.monotonic') as clock:
            clock.return_value = 100
            bridge.refresh(force=True)
            self.assertAlmostEqual(bridge.next_poll, 100.1)
            clock.return_value = 103
            bridge.refresh(force=True)
            self.assertAlmostEqual(bridge.next_poll, 103.35, msg='Unchanged for two seconds: slow polling')
            state['foreground'] = 2
            clock.return_value = 104
            bridge.refresh(force=True)
            self.assertAlmostEqual(bridge.next_poll, 104.1, msg='A focus change restores fast polling')

    def test_v1_extension_found_on_a_retry_never_keeps_arrow_keys(self):
        from linux_desktop import LinuxHotkeys
        fake = DesktopBridge()
        attempts, methods = [], []
        def call(method, *args):
            methods.append(method)
            if method == 'Attach':
                attempts.append(method)
                labels = {} if len(attempts) == 1 else {'top': 'Ctrl+Alt+Up', 'left': 'Ctrl+Alt+Left'}
                return (json.dumps({'labels': labels, 'error': 'busy' if not labels else None}),)
            if method == 'Detach':
                return (None,)
            return (json.dumps({'version': 1, 'events': [], 'labels': {}}),)
        subset = Mock(labels={'observatory': 'Ctrl+Alt+F'})
        legacy = Mock(labels={'cycle_next': 'Ctrl+Alt+Page_Down'})
        with patch('linux_desktop.bridge', return_value=fake), patch.object(fake, 'call', side_effect=call), \
             patch('platform_runtime.discovery_enabled', return_value=True), \
             patch('linux_legacy_shortcuts.clear_owned'), \
             patch('linux_legacy_shortcuts.LegacyShortcuts', side_effect=[subset, legacy]) as factory, \
             patch('linux_desktop.time.monotonic') as clock:
            clock.return_value = 0
            hotkeys = LinuxHotkeys()
            self.assertEqual(len(attempts), 1)
            # No labels and no action list: v1 or v2. The v2 subset starts first.
            self.assertEqual(factory.call_args.args[2], {'toggle_visibility': 'Return', 'observatory': 'f'})
            clock.return_value = 4
            hotkeys.poll()
            self.assertIn('Detach', methods, 'The v1 arrow grabs must be released at once')
            hotkeys.poll()
            subset.close.assert_called_once()
            self.assertEqual(factory.call_count, 2)
            self.assertIsNone(factory.call_args.args[2], 'v1 needs every action, placement included')
            clock.return_value = 20
            hotkeys.poll()
        self.assertEqual(len(attempts), 2, 'No further Attach once named shortcuts took over')
        self.assertEqual(hotkeys.labels, {'cycle_next': 'Ctrl+Alt+Page_Down'})

    def test_partially_held_shortcuts_stop_retrying_after_two_minutes(self):
        bridge = DesktopBridge()
        bridge.want_shortcuts = True
        partial = {'cycle_next': 'Ctrl+Alt+Page_Down', 'cycle_previous': 'Ctrl+Alt+Page_Up'}
        actions = ['cycle_next', 'cycle_previous', 'toggle_visibility', 'observatory']
        def call(method):
            if method == 'Attach':
                return (json.dumps({'labels': partial, 'error': 'busy', 'actions': actions}),)
            return (json.dumps({'version': 1, 'labels': partial, 'events': []}),)
        with patch.object(bridge, 'call', side_effect=call) as calls, patch('linux_desktop.time.monotonic') as clock:
            for instant in range(0, 300, 3):
                clock.return_value = instant
                bridge.refresh(force=True)
            attempts = sum(c.args[0] == 'Attach' for c in calls.call_args_list)
        self.assertLessEqual(attempts, 42, 'Retries stop once the occupied key outlasts the login race')
        self.assertEqual(bridge.labels, partial, 'Working shortcuts stay registered')

    def test_accelerators_compare_regardless_of_spelling(self):
        from linux_legacy_shortcuts import normalize
        self.assertEqual(normalize('<Primary><Alt>F'), normalize('<Control><Alt>f'))
        self.assertEqual(normalize('<Alt><Ctrl>f'), normalize('<Control><Alt>f'))
        self.assertNotEqual(normalize('<Control><Alt>Return'), normalize('<Control><Alt>f'))

    def test_monitor_selection_preserves_negative_origins(self):
        desktop = SimpleNamespace(refresh=lambda: {'pointer': [-100, 100],
            'monitors': [[-1600, 30, 0, 900], [0, 30, 1920, 1080]]})
        with patch('linux_desktop.bridge', return_value=desktop):
            self.assertEqual(work_area(), (-1600, 30, 0, 900))
            self.assertEqual(work_area((100, 100)), (0, 30, 1920, 1080))

    def test_duplicate_frame_titles_and_tab_titles_are_not_guessed(self):
        records = [tab(), tab('tab-b', frame='frame-b')]
        self.assertEqual(window_tabs(window(), records), [])
        records = [tab(), tab('tab-b')]
        self.assertEqual(match_terminal({'title': 'project'}, {'terminal_pid': 40}, [window()], records), {})

    def test_exact_inactive_tab_can_be_bound_without_selecting_it(self):
        records = [tab(selected=False), tab('tab-b', title='another')]
        result = match_terminal({'title': 'project'}, {'terminal_pid': 40}, [window()], records)
        self.assertEqual(result['tab_id'], 'tab-a')
        self.assertFalse(result['selected'])

    def test_single_tab_fallback_requires_unique_cli_ownership(self):
        client = {'terminal_pid': 40}
        self.assertEqual(match_terminal({}, client, [window()], [tab()]), {})
        client['terminal_unique'] = True
        self.assertEqual(match_terminal({}, client, [window()], [tab()])['tab_id'], 'tab-a')
        self.assertEqual(match_terminal({}, client, [window(), window(2)], [tab()]), {})


if __name__ == '__main__':
    unittest.main()
