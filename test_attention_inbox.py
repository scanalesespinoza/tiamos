import os
import sys
import unittest
from unittest.mock import Mock

from attention_inbox import AttentionWindow, counter_text, filter_rows, fold


def row(kind='error', available=True):
    return dict(key=kind + ':a:10', id='a', kind=kind, at=10, session='Codex · Example',
                reason='Observed event', age='10s', available=available, stale=not available)



def sample():
    return [dict(key='input:a:1', id='a', kind='input', at=1, session='Claude · Migración de Sesión',
                 reason='Necesita tu respuesta', age='1 min', available=True, stale=False),
            dict(key='error:b:2', id='b', kind='error', at=2, session='Codex · Landing',
                 reason='Error de herramienta observado', age='2 min', available=True, stale=False),
            dict(key='result:c:3', id='c', kind='result', at=3, session='Codex · Migración API',
                 reason='Resultado por revisar', age='3 min', available=False, stale=True)]


class FilterTests(unittest.TestCase):
    def test_search_ignores_case_and_accents_and_needs_every_word(self):
        self.assertEqual(fold('Migración SESIÓN'), 'migracion sesion')
        self.assertEqual([r['id'] for r in filter_rows(sample(), 'MIGRACION')], ['a', 'c'])
        self.assertEqual([r['id'] for r in filter_rows(sample(), 'migración sesion')], ['a'])
        self.assertEqual([r['id'] for r in filter_rows(sample(), 'revisar')], ['c'], 'Reasons are searched too')

    def test_kind_filter_combines_with_search_and_zero_matches(self):
        self.assertEqual([r['id'] for r in filter_rows(sample(), '', 'error')], ['b'])
        self.assertEqual([r['id'] for r in filter_rows(sample(), 'migracion', 'result')], ['c'])
        self.assertEqual(filter_rows(sample(), 'migracion', 'error'), [])
        self.assertEqual(len(filter_rows(sample(), '   ')), 3, 'Blank search keeps everything')

    def test_counter_shows_filtered_and_total(self):
        self.assertEqual(counter_text(0, 0), 'Sin avisos')
        self.assertEqual(counter_text(3, 3), '3 avisos')
        self.assertEqual(counter_text(1, 1), '1 aviso')
        self.assertEqual(counter_text(1, 3), '1 de 3 avisos')


@unittest.skipUnless(sys.platform in ('win32', 'darwin') or os.environ.get('DISPLAY'), 'Native desktop display')
class AttentionWindowTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        self.root = tk.Tk()
        self.root.withdraw()
        self.rows = [row()]
        self.open = Mock()
        self.ack = Mock(side_effect=lambda _: self.rows.clear())
        self.window = AttentionWindow(self.root, lambda: self.rows, self.open, self.ack)

    def tearDown(self):
        self.root.destroy()

    def test_lazy_window_open_acknowledgment_and_empty_state(self):
        self.window.refresh()
        self.assertIsNone(self.window.window)
        self.window.show()
        self.root.update_idletasks()
        self.assertEqual(len(self.window.tree.get_children()), 1)
        self.window.open_selected()
        self.open.assert_called_once_with('a')
        self.window.mark_seen()
        self.ack.assert_called_once()
        self.assertEqual(self.window.tree.get_children(), ())
        self.assertIn('No hay avisos', self.window.message.get())
        self.assertEqual(str(self.window.open_button['state']), 'disabled')

    def test_live_request_cannot_be_dismissed_and_stale_session_cannot_be_opened(self):
        self.rows[:] = [row('input')]
        self.window.show()
        self.assertEqual(str(self.window.seen_button['state']), 'disabled')
        self.window.mark_seen()
        self.ack.assert_not_called()
        self.rows[:] = [row(available=False)]
        self.window.refresh()
        self.window.open_selected()
        self.open.assert_not_called()
        self.window.mark_seen()
        self.ack.assert_called_once()

    def test_age_refresh_preserves_selection_and_hidden_window_does_no_work(self):
        self.rows[:] = [row('input'), row()]
        self.window.show()
        self.window.tree.selection_set('error:a:10')
        self.rows[0]['age'] = '11s'
        self.window.refresh()
        self.assertEqual(self.window.tree.selection(), ('error:a:10',))
        self.window.window.withdraw()
        self.window.get_rows = Mock(side_effect=AssertionError('Hidden window rendered'))
        self.window.refresh()

    def test_session_removed_between_refresh_and_click_is_not_opened(self):
        self.window.show()
        self.rows.clear()
        self.window.open_selected()
        self.open.assert_not_called()
        self.assertEqual(self.window.tree.selection(), ())


    def test_filters_counter_empty_state_and_no_new_reads(self):
        self.rows[:] = sample()
        self.window.show()
        self.root.update_idletasks()
        self.assertEqual(self.window.counter.get(), '3 avisos')
        reads = Mock(side_effect=AssertionError('Filtering must not read sessions again'))
        self.window.get_rows = reads
        self.window.query.set('migracion')
        self.assertEqual(self.window.tree.get_children(), ('input:a:1', 'result:c:3'))
        self.assertEqual(self.window.counter.get(), '2 de 3 avisos')
        self.window.kind_choice.set('Error de herramienta')
        self.window._render()
        self.assertEqual(self.window.tree.get_children(), ())
        self.assertIn('Ningún aviso coincide', self.window.message.get())
        self.assertIn('3 avisos pendientes', self.window.message.get())
        self.assertEqual(str(self.window.open_button['state']), 'disabled')

    def test_selection_is_stable_across_filters_and_new_notices(self):
        self.rows[:] = sample()
        self.window.show()
        self.window.tree.selection_set('result:c:3')
        self.window.query.set('migracion')
        self.assertEqual(self.window.tree.selection(), ('result:c:3',))
        self.rows.insert(0, dict(sample()[1], key='error:d:4', id='d', session='Codex · Migración nueva'))
        self.window.refresh()
        self.assertEqual(self.window.tree.selection(), ('result:c:3',), 'A new notice does not steal the selection')
        self.window.query.set('landing')
        self.assertEqual(self.window.tree.selection(), ('error:b:2',), 'A filtered-out selection moves to the first match')

    def test_keyboard_search_list_and_escape(self):
        self.rows[:] = sample()
        self.window.show()
        self.window._focus_search()
        self.window.query.set('zzz')
        self.window._escape_search()
        self.assertEqual(self.window.query.get(), '', 'First Esc clears the search')
        self.assertTrue(self.window.visible())
        self.window._to_list()
        self.assertEqual(self.window.tree.selection(), ('input:a:1',))
        self.window._from_top()
        self.window._escape_search()
        self.assertFalse(self.window.visible(), 'Esc on an empty search closes the inbox')

    def test_escape_from_list_clears_filters_and_reopening_starts_unfiltered(self):
        self.rows[:] = sample()
        self.window.show()
        self.window.query.set('landing')
        self.window._to_list()
        self.window._escape()
        self.assertEqual((self.window.query.get(), self.window.kind()), ('', 'all'))
        self.assertTrue(self.window.visible(), 'The first Esc only removes the filters')
        self.window.kind_choice.set('Turno interrumpido')
        self.window._render()
        self.assertIn('Esc quita la búsqueda y el filtro', self.window.message.get())
        self.window.window.withdraw()  # closed with the window manager, filter still set
        self.window.show()
        self.assertEqual(self.window.counter.get(), '3 avisos', 'Reopening shows every notice')


if __name__ == '__main__':
    unittest.main()
