import unittest

from avatar_order import Spotlight, ago_text, event_at, finished_at, groups, is_active


def chat(state='working', phase='Edición de archivos', live=True, **activity):
    return {'state': state, 'terminal': {'live': live}, 'activity': dict(phase=phase, **activity)}


class OrderTests(unittest.TestCase):
    def test_active_and_inactive_groups_are_newest_first(self):
        chats = {'old-work': chat(started_at=100), 'new-work': chat(started_at=300),
                 'asks': chat(phase='Esperando intervención', started_at=50),
                 'done': chat('sleeping', 'Turno finalizado', started_at=10, finished_at=400),
                 'stopped': chat('sleeping', 'Turno interrumpido', started_at=10, finished_at=200),
                 'closed': chat('sleeping', 'Turno finalizado', live=False, finished_at=500)}
        active, inactive, times = groups(chats, {'asks': 350})
        self.assertEqual(active, ['asks', 'new-work', 'old-work'], 'A request for an answer is a recent update')
        self.assertEqual(inactive, ['closed', 'done', 'stopped'])
        self.assertEqual(times['done'], 400)

    def test_tool_actions_do_not_reorder_working_sessions(self):
        quiet = chat(started_at=100, updated_at=101)
        busy = chat(started_at=90, updated_at=999, actions=[{'label': 'x', 'at': 999, 'outcome': 'ok'}])
        self.assertEqual(groups({'quiet': quiet, 'busy': busy})[0], ['quiet', 'busy'])

    def test_finished_time_only_for_inactive_sessions_and_valid_numbers(self):
        self.assertEqual(finished_at(chat('sleeping', 'Turno finalizado', finished_at=50, last_completed_at=40)), 50)
        self.assertEqual(finished_at(chat(finished_at=50)), 0, 'A working session has not finished')
        self.assertEqual(finished_at(chat('sleeping', 'Turno finalizado', finished_at=float('nan'))), 0)
        self.assertEqual(event_at(chat(started_at=True)), 0)
        self.assertTrue(is_active(chat(phase='Esperando una herramienta')))
        self.assertFalse(is_active(dict(chat(), unavailable=True)))

    def test_ago_text(self):
        self.assertEqual(ago_text(20, compact=True), 'recién')
        self.assertEqual(ago_text(12 * 60 + 5), 'hace 12 min')
        self.assertEqual(ago_text(3 * 3600 + 120, compact=True), 'hace 3 h')
        self.assertEqual(ago_text(3 * 3600 + 120), 'hace 3 h 02 min')
        self.assertEqual(ago_text(2 * 86400), 'hace 2 d')


class SpotlightTests(unittest.TestCase):
    def test_baseline_then_newest_blinks_until_attended(self):
        spotlight = Spotlight()
        self.assertIsNone(spotlight.update({'a': 100, 'b': 200}), 'Startup events are a baseline')
        self.assertEqual(spotlight.update({'a': 300, 'b': 200}), 'a')
        self.assertEqual(spotlight.update({'a': 300, 'b': 200}), 'a', 'Blinking persists without attention')
        spotlight.attend('a', {'a': 300})
        self.assertIsNone(spotlight.update({'a': 300, 'b': 200}))
        self.assertEqual(spotlight.update({'a': 300, 'b': 400}), 'b')
        self.assertEqual(spotlight.update({'a': 500, 'b': 400}), 'a', 'Only the newest event blinks')

    def test_new_sessions_count_and_departed_ones_are_forgotten(self):
        spotlight = Spotlight()
        spotlight.update({'a': 100})
        self.assertEqual(spotlight.update({'a': 100, 'new': 150}), 'new')
        spotlight.attend('new', {'new': 150})
        spotlight.update({'a': 100})
        self.assertNotIn('new', spotlight.seen)
        self.assertIsNone(spotlight.update({}))


if __name__ == '__main__':
    unittest.main()
