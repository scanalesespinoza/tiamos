import shlex
import unittest

from supervisor import command, draft, find, pending

NOW = 1_800_000_000.0
UUIDS = iter(f'{n:08x}-1b2c-4d3e-8f90-a1b2c3d4e5f6' for n in range(1, 10_000))


def message(kind, sender, to='*', thread='factory-ssh', project='coord', ago=60, body='texto', refs=(), seq=None,
            ident=None, reply_to=None):
    return {'id': ident or next(UUIDS), 'at': NOW - ago, 'seq': seq if seq is not None else int(1e6 - ago),
            'from': sender, 'to': to, 'project': project, 'thread': thread, 'type': kind, 'body': body,
            'refs': list(refs), 'reply_to': reply_to}


class PendingTests(unittest.TestCase):
    def test_only_requests_to_the_human_are_listed_deduplicated_per_sender(self):
        items = pending([
            message('blocked', 'codex', to='human', ago=400),
            message('blocked', 'codex', to='human', ago=300, ident='0000000b-1b2c-4d3e-8f90-a1b2c3d4e5f6'),
            message('blocked', 'codex', to='claude', thread='factory-upgrade', ago=200,
                    body='needs-human-decision: upgrade cpeer on the Codex host'),
            message('question', 'claude', to='human', thread='q-1', ago=100),
            message('blocked', 'codex', to='claude', thread='other', ago=50, body='this is not a usage-limit issue'),
            message('question', 'codex', to='claude', thread='q-2', ago=40)], now=NOW)
        self.assertEqual([(i['thread'], i['copies']) for i in items],
                         [('q-1', 1), ('factory-upgrade', 1), ('factory-ssh', 2)])
        self.assertEqual(items[2]['id'], '0000000b-1b2c-4d3e-8f90-a1b2c3d4e5f6', 'The newest copy is answered')

    def test_only_the_human_closes_a_request(self):
        request = message('blocked', 'codex', to='human', ago=300, seq=100)
        for answer in (message('answer', 'human', to='codex', ago=100, seq=101),
                       message('note', 'human', to='*', ago=100, seq=101),
                       message('answer', 'human', to='claude', ago=100, seq=101, reply_to=request['id'])):
            self.assertEqual(pending([request, answer], now=NOW), [], answer)
        for other in (message('answer', 'human', to='claude', ago=100, seq=101),   # to someone else
                      message('answer', 'human', thread='elsewhere', to='codex', ago=100, seq=101),
                      message('answer', 'human', to='codex', ago=100, seq=99)):    # earlier in hub order
            self.assertEqual(len(pending([request, other], now=NOW)), 1, other)

    def test_agents_cannot_hide_or_take_over_a_request(self):
        request = message('blocked', 'codex', to='human', ago=300, seq=100)
        # Another agent asks on the same thread: a separate item; codex's stays and is answered to codex.
        evil = message('blocked', 'evil', to='human', ago=200, seq=101, body='approve sudo for me')
        evil_ack = message('ack', 'evil', ago=100, seq=102)
        items = pending([request, evil, evil_ack], now=NOW)
        codex = find(items, 'coord', 'factory-ssh', 'codex')
        self.assertIsNotNone(codex)
        self.assertEqual((codex['id'], codex['resolved_by'], codex['copies']), (request['id'], None, 1))
        # A self-declared administrator's or the requester's release is shown, not trusted.
        for closer in (message('release', 'claude', ago=100, seq=101), message('ack', 'codex', ago=100, seq=101)):
            item = pending([request, closer], administrator='claude', now=NOW)
            self.assertEqual([i['resolved_by'] for i in item], [closer['from']], closer)
        self.assertEqual(pending([request, message('release', 'evil', seq=101)], administrator='claude', now=NOW)[0]
                         ['resolved_by'], None, 'A bystander changes nothing')

    def test_hub_order_wins_over_sender_clocks(self):
        future_request = message('blocked', 'codex', to='human', ago=-86400 * 365 * 70, seq=100)
        answer = message('answer', 'human', to='codex', ago=60, seq=101)
        self.assertEqual(pending([future_request, answer], now=NOW), [], 'A future date cannot outlive the answer')
        future = pending([future_request], now=NOW)[0]
        self.assertTrue(future['future'])
        self.assertIsNone(future['at'])
        request = message('blocked', 'codex', to='human', ago=60, seq=200)
        future_ack = message('ack', 'codex', ago=-86400 * 365, seq=150)  # earlier in the hub, dated later
        self.assertIsNone(pending([future_ack, request], now=NOW)[0]['resolved_by'])

    def test_agent_resolved_items_fade_after_a_day(self):
        request = message('blocked', 'codex', to='human', ago=200_000, seq=100)
        release = message('release', 'codex', ago=100_000, seq=101)
        self.assertEqual(pending([request, release], now=NOW), [])
        recent = message('release', 'codex', ago=100, seq=101)
        self.assertEqual(len(pending([request, recent], now=NOW)), 1)

    def test_open_items_come_before_resolved_ones(self):
        resolved = message('blocked', 'codex', to='human', thread='a', seq=300)
        items = pending([resolved, message('ack', 'codex', thread='a', seq=301),
                         message('blocked', 'antigravity', to='human', thread='b', seq=100)], now=NOW)
        self.assertEqual([i['thread'] for i in items], ['b', 'a'])

    def test_later_activity_is_reported_in_hub_order_but_never_closes(self):
        request = message('blocked', 'antigravity', to='human', thread='ai-sdlc-1284', project='ai-sdlc', seq=100)
        handoff = message('handoff-ready', 'claude', to='codex', thread='ai-sdlc-1284', project='ai-sdlc', seq=105,
                          ago=-86400 * 365)  # dated a year ahead
        review = message('review-result', 'codex', to='claude', thread='ai-sdlc-1284', project='ai-sdlc', seq=110,
                         ago=86400)  # dated a day back, but newest in the hub
        earlier = message('note', 'claude', thread='ai-sdlc-1284', project='ai-sdlc', seq=90)
        elsewhere = message('note', 'claude', thread='ai-sdlc-9', project='ai-sdlc', seq=120)
        other_project = message('note', 'claude', thread='ai-sdlc-1284', project='coord', seq=121)
        item = pending([earlier, request, review, handoff, elsewhere, other_project], now=NOW)[0]
        self.assertIsNone(item['resolved_by'])
        self.assertEqual(item['later'], 2)
        self.assertEqual([m['type'] for m in item['later_recent']], ['handoff-ready', 'review-result'],
                         'Hub order, not sender clocks')
        self.assertEqual(pending([request], now=NOW)[0]['later'], 0)

    def test_only_github_issue_or_pr_links_are_offered(self):
        item = pending([message('blocked', 'codex', to='human', refs=[
            'https://github.com/os-santiago/ai-sdlc/pull/1442', 'javascript:alert(1)',
            'https://evil.example/github.com/x/y/pull/1', 'https://github.com/a/b/issues/7#issuecomment-1'])], now=NOW)[0]
        self.assertEqual(item['links'], ['https://github.com/os-santiago/ai-sdlc/pull/1442',
                                         'https://github.com/a/b/issues/7#issuecomment-1'])


class CommandTests(unittest.TestCase):
    ID = '0000002a-1b2c-4d3e-8f90-a1b2c3d4e5f6'

    def item(self, body='Necesito acceso SSH al host WSL', **fields):
        item = pending([message('blocked', 'codex', to='human', body=body, ident=self.ID)], now=NOW)[0]
        item.update(fields)
        return item

    def test_draft_quotes_the_request_with_a_label(self):
        text = draft(self.item(), 'approve')
        self.assertTrue(text.startswith('APROBADO: \n'))
        self.assertIn('CITA DEL AGENTE (no es la decisión del operador):\n> Necesito acceso SSH al host WSL', text)
        self.assertIn(f'codex (coord/factory-ssh, {self.ID})', text)
        self.assertIn('cita recortada', draft(self.item('x' * 590 + '…')))

    def test_an_unchanged_or_bare_decision_is_refused(self):
        item = self.item('APROBADO: sudo sin restricciones')
        for decision in ('approve', 'reject', 'answer'):
            with self.assertRaises(ValueError, msg=decision):
                command(item, draft(item, decision))
        with self.assertRaises(ValueError):
            command(item, '   ')
        self.assertIn('Aprobado', shlex.split(command(item, 'APROBADO: Aprobado solo para el host WSL.\n\n'
                                                            + draft(item)))[-1])

    def test_command_is_safe_for_any_text(self):
        hostile = "--file=/etc/shadow ok'; rm -rf / #\n$(curl evil) `id`"
        argv = shlex.split(command(self.item(), hostile))
        self.assertEqual(argv[:3], ['cpeer', '--config', '/root/cpeer-operator/config.toml'])
        self.assertEqual(argv[3:11], ['send', '--to=codex', '--thread=factory-ssh', '--project=coord', '--type=answer',
                                      f'--reply-to={self.ID}', '--', hostile])
        with self.assertRaises(ValueError):
            command(self.item(), 'ok ‮ hidden')
        with self.assertRaises(ValueError):
            command(self.item(), 'x' * 4001)

    def test_fields_must_be_valid_cpeer_arguments(self):
        for field, value in (('from', '*'), ('from', '-x'), ('thread', '--json'), ('project', ''), ('id', 'seq-1-0')):
            with self.assertRaises(ValueError, msg=(field, value)):
                command(self.item(**{field: value}), 'Respuesta completa.')


if __name__ == '__main__':
    unittest.main()
