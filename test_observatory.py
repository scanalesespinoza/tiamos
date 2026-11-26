import unittest

from observatory import EventFeed, QUIET_AFTER, area_totals, blend, condition, group_by_project, layout_rooms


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
