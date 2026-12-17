import os
import unittest

from observatory import (EventFeed, QUIET_AFTER, area_totals, blend, build_map, condition, group_by_project,
                         layout_rooms, short_path)


def chat(ident='a', state='working', phase='Edición de archivos', actions=(), live=True, **activity):
    return {'id': ident, 'title': 'Sesión ' + ident, 'state': state, 'project': 'repo',
            'terminal': {'live': live}, 'activity': dict(phase=phase, actions=list(actions), **activity)}


class ConditionTests(unittest.TestCase):
    def test_input_requires_intervention(self):
        self.assertEqual(condition(chat(phase='Esperando intervención'), now=10)[:2], ('input', 'intervention'))

    def test_latest_tool_error_is_a_problem_while_working(self):
        code, severity, reason = condition(chat(actions=[{'label': 'Pruebas', 'at': 9, 'outcome': 'error'}],
                                                updated_at=9), now=10)
        self.assertEqual((code, severity), ('error', 'problem'))
        self.assertIn('error', reason)

    def test_silence_is_reported_as_elapsed_time_not_as_a_diagnosis(self):
        code, severity, reason = condition(chat(updated_at=100), now=100 + QUIET_AFTER + 5)
        self.assertEqual((code, severity), ('quiet', 'problem'))
        self.assertTrue(reason.startswith('Sin señales nuevas hace 5 min'))
        self.assertEqual(condition(chat(updated_at=100), now=150)[:2], ('working', 'active'))

    def test_unread_result_needs_review_and_closed_cli_is_offline(self):
        finished = chat(state='sleeping', phase='Turno finalizado', finished_at=5)
        self.assertEqual(condition(finished, unread=True, now=10)[:2], ('result', 'review'))
        self.assertEqual(condition(finished, unread=False, now=10)[:2], ('completed', 'idle'))
        self.assertEqual(condition(chat(live=False), now=10)[:2], ('closed', 'offline'))
        self.assertEqual(condition(dict(chat(), unavailable=True), now=10)[:2], ('unavailable', 'offline'))


class LayoutTests(unittest.TestCase):
    def test_rooms_ordered_by_most_urgent_member(self):
        groups = group_by_project({'a': ('calm', 'idle', 'A'), 'b': ('busy', 'active', 'B'),
                                   'c': ('urgent', 'idle', 'C'), 'd': ('urgent', 'intervention', 'D')})
        self.assertEqual([(project, idents, worst) for project, idents, worst in groups],
                         [('urgent', ['d', 'c'], 'intervention'), ('busy', ['b'], 'active'), ('calm', ['a'], 'idle')])

    def test_rooms_wrap_without_overlapping_and_fit_cards(self):
        rooms, height = layout_rooms([3, 1, 2], 760, (200, 100))
        boxes = [(x, y, x + w, y + h) for x, y, w, h, _cards in rooms]
        for index, first in enumerate(boxes):
            self.assertLessEqual(first[2], 760)
            for second in boxes[index + 1:]:
                self.assertFalse(first[0] < second[2] and second[0] < first[2]
                                 and first[1] < second[3] and second[1] < first[3])
        for x, y, w, h, cards in rooms:
            for cx, cy in cards:
                self.assertTrue(x <= cx and cx + 200 <= x + w and y <= cy and cy + 100 <= y + h)
        self.assertEqual(height, max(box[3] for box in boxes) + 14)
        self.assertEqual(layout_rooms([], 800, (200, 100)), ([], 0))

    def test_blend_mixes_toward_background(self):
        self.assertEqual(blend('#ffffff', '#000000', .5), '#808080')
        self.assertEqual(blend('#77e4c8', '#161d29', 1), '#77e4c8')

    def test_area_totals_ignore_malformed_counts(self):
        stats = {'areas': {'editing': {'ok': 2, 'errors': 1}, 'validation': {'ok': 'x'}}}
        totals = area_totals([{'activity': {'stats': stats}}, {}])
        self.assertEqual(totals['editing'], 3)
        self.assertEqual(totals['validation'], 0)


def resource(path, access, at, **extra):
    return dict(path=path, last_access=access, last_at=at, **{access: 1}, **extra)


@unittest.skipIf(os.name == 'nt', 'POSIX path fixtures; Windows uses native paths')
class FilesystemMapTests(unittest.TestCase):
    def test_tree_groups_projects_outside_paths_and_services(self):
        sessions = [{'id': 'a', 'cwd': '/w/git/one', 'resources': [
                        resource('/w/git/one/src/app/main.py', 'write', 50),
                        resource('/w/git/one/README.md', 'read', 40),
                        resource('/w/git/two/shared.py', 'read', 45),
                        resource('/etc/hosts', 'read', 30),
                        resource('web:example.com', 'read', 20, kind='web')]},
                    {'id': 'b', 'cwd': '/w/git/two', 'resources': [resource('/w/git/one/README.md', 'read', 60)]}]
        nodes, depth, rows, anchors = build_map(sessions)
        index = {node['key']: node for node in nodes}
        self.assertEqual(index['root:/w/git']['label'], '/w/git')
        self.assertEqual(index['/w/git/one/src/app']['label'], 'src/app', 'Single-child chains collapse')
        self.assertEqual(index['/w/git/one/src/app/main.py']['kind'], 'file')
        self.assertEqual(index['/w/git/two/shared.py']['parent'], '/w/git/two', 'Resources belong to their project')
        self.assertEqual(index['/w/git/one/README.md']['sessions'], {'a', 'b'})
        self.assertEqual(index['/etc/hosts']['parent'], 'outside:')
        self.assertEqual(index['/etc/hosts']['label'], '/etc/hosts')
        self.assertEqual(index['web:example.com']['parent'], 'services:')
        self.assertEqual(anchors['b'], {'project': '/w/git/two', 'trail': ['/w/git/one/README.md']})
        self.assertEqual(anchors['a']['trail'][0], '/w/git/one/src/app/main.py')
        self.assertEqual(rows, len([node for node in nodes if not node['children']]))
        for node in nodes:
            if node['children']:
                rows_of = [index[child]['row'] for child in node['children']]
                self.assertTrue(min(rows_of) <= node['row'] <= max(rows_of))

    def test_older_resources_beyond_the_limit_are_counted_not_drawn(self):
        items = [resource(f'/w/p/f{index}.py', 'read', index) for index in range(20)]
        nodes, _depth, _rows, anchors = build_map([{'id': 'a', 'cwd': '/w/p', 'resources': items}], per_project=5)
        index = {node['key']: node for node in nodes}
        self.assertEqual(index['/w/p']['hidden'], 15)
        self.assertIn('/w/p/f19.py', index)
        self.assertNotIn('/w/p/f0.py', index)
        self.assertEqual(anchors['a']['trail'][0], '/w/p/f19.py')

    def test_empty_and_short_paths(self):
        self.assertEqual(build_map([{'id': 'a', 'cwd': '', 'resources': []}])[0], [])
        self.assertEqual(short_path('/home/u/w/x', home='/home/u'), '~/w/x')
        self.assertEqual(short_path('/srv/x', home='/home/u'), '/srv/x')


class FreshnessTests(unittest.TestCase):
    def test_header_says_whether_the_view_is_live(self):
        from observatory import ObservatoryWindow
        view = ObservatoryWindow(None, {})
        self.assertEqual(view._freshness(2, 100), '2 sesiones · esperando datos')
        view.observe([], now=100)
        view.last_observed = 100
        self.assertEqual(view._freshness(1, 102), '1 sesión · en vivo · datos de hace 2 s')
        self.assertEqual(view._freshness(1, 130), '1 sesión · sin datos nuevos hace 30 s')
        view.available = lambda: False
        self.assertEqual(view._freshness(1, 102), 'Sin conexión con los lectores')


class WindowsPathTests(unittest.TestCase):
    """Windows path semantics on every platform: drives must never crash the map."""

    def test_projects_and_resources_on_different_drives(self):
        import ntpath
        import types
        from unittest.mock import patch
        import observatory
        fake_os = types.SimpleNamespace(path=ntpath, sep='\\', curdir='.', pardir='..')
        sessions = [{'id': 'a', 'cwd': 'C:\\w\\p', 'resources': [
                        resource('C:\\w\\p\\src\\app.py', 'write', 50),
                        resource('D:\\data\\f.txt', 'read', 40)]},
                    {'id': 'b', 'cwd': 'D:\\q', 'resources': [resource('D:\\q\\README.md', 'read', 30)]}]
        with patch.object(observatory, 'os', fake_os):
            nodes, _depth, _rows, anchors = observatory.build_map(sessions)
        index = {node['key']: node for node in nodes}
        self.assertEqual(index['root:']['label'], observatory.MANY_ROOTS)
        self.assertIn('C:\\w\\p\\src\\app.py', index)
        self.assertEqual(index['D:\\data\\f.txt']['parent'], 'outside:', 'Out-of-project paths keep their drive')
        self.assertEqual(anchors['a']['trail'][0], 'C:\\w\\p\\src\\app.py')
        self.assertIn('D:\\data\\f.txt', anchors['a']['trail'])
        self.assertEqual(index['D:\\q\\README.md']['parent'], 'D:\\q')


class EventFeedTests(unittest.TestCase):
    def test_baseline_then_transitions_and_new_actions(self):
        feed = EventFeed()
        first = chat(actions=[{'label': 'Exploración de archivos', 'at': 95, 'outcome': 'ok'}], started_at=90)
        feed.observe([first], now=100)
        kinds = [event['kind'] for event in feed.events]
        self.assertEqual(kinds, ['action', 'system'])
        feed.observe([first], now=102)
        self.assertEqual(len(feed.events), 2, 'Unchanged snapshots must not repeat events')
        error = {'label': 'Pruebas y validación', 'at': 104, 'outcome': 'error'}
        feed.observe([chat(phase='Esperando intervención', started_at=90,
                           actions=[error, first['activity']['actions'][0]])], now=105)
        new = [(event['kind'], event['tone']) for event in list(feed.events)[2:]]
        self.assertEqual(new, [('action', 'error'), ('input', 'attention')])
        feed.observe([chat(state='sleeping', phase='Turno finalizado', started_at=90, finished_at=110,
                           actions=[error])], now=111)
        self.assertEqual(feed.events[-1]['kind'], 'completed')

    def test_appearance_closing_and_departure(self):
        feed = EventFeed()
        feed.observe([chat('a')], now=1)
        feed.observe([chat('a'), chat('b')], now=2)
        self.assertEqual(feed.events[-1]['kind'], 'appeared')
        feed.observe([chat('a', live=False)], now=3)
        kinds = [event['kind'] for event in list(feed.events)[-2:]]
        self.assertEqual(sorted(kinds), ['closed', 'gone'])
        gone = next(event for event in feed.events if event['kind'] == 'gone')
        self.assertEqual(gone['title'], 'Sesión b')
        self.assertEqual([event['kind'] for event in feed.lane('a', 0)], ['closed'])

    def test_feed_is_bounded(self):
        feed = EventFeed(limit=5)
        for index in range(20):
            feed.system(f'evento {index}', now=index)
        self.assertEqual(len(feed.events), 5)
        self.assertEqual(feed.recent(2)[0]['text'], 'evento 19')


if __name__ == '__main__':
    unittest.main()
