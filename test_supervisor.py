import shlex
import unittest

import supervisor
from supervisor import command, draft, pending

NOW = 1_800_000_000.0


def message(kind, sender, to='*', thread='factory-ssh', project='coord', ago=60, body='texto', refs=(), seq=None, ident=None):
    return {'id': ident or f'{kind}-{sender}-{ago}', 'at': NOW - ago, 'seq': seq if seq is not None else int(NOW - ago),
            'from': sender, 'to': to, 'project': project, 'thread': thread, 'type': kind, 'body': body,
            'refs': list(refs)}


class PendingTests(unittest.TestCase):
    def test_only_requests_to_the_human_are_listed_deduplicated_by_thread(self):
        items = pending([
            message('blocked', 'codex', to='human', ago=400, ident='a'),
            message('blocked', 'codex', to='human', ago=300, ident='b'),  # duplicate listener delivery
            message('blocked', 'codex', to='claude', thread='factory-upgrade', ago=200,
                    body='needs-human-decision: upgrade cpeer on the Codex host'),
            message('question', 'claude', to='human', thread='q-1', ago=100),
            message('blocked', 'codex', to='claude', thread='other', ago=50, body='waiting for review'),
            message('question', 'codex', to='claude', thread='q-2', ago=40)])
        self.assertEqual([(i['thread'], i['copies']) for i in items],
                         [('q-1', 1), ('factory-upgrade', 1), ('factory-ssh', 2)])
        self.assertEqual(items[2]['id'], 'b', 'The newest copy is the one answered')

    def test_resolution_by_human_administrator_or_requester(self):
        request = message('blocked', 'codex', to='human', ago=300)
        for resolver in (message('answer', 'human', to='codex', ago=100),
                         message('note', 'human', ago=100),
                         message('release', 'claude', ago=100),
                         message('ack', 'codex', ago=100)):
            self.assertEqual(pending([request, resolver], administrator='claude'), [], resolver['type'])
        for not_resolving in (message('release', 'antigravity', ago=100),       # a bystander
                              message('answer', 'human', thread='elsewhere', ago=100),
                              message('answer', 'human', to='codex', ago=400)):  # older than the request
            self.assertEqual(len(pending([request, not_resolving], administrator='claude')), 1, not_resolving)

    def test_only_github_issue_or_pr_links_are_offered(self):
        item = pending([message('blocked', 'codex', to='human', refs=[
            'https://github.com/os-santiago/ai-sdlc/pull/1442', 'javascript:alert(1)',
            'https://evil.example/github.com/x/y/pull/1', 'https://github.com/a/b/issues/7#issuecomment-1'])])[0]
        self.assertEqual(item['links'], ['https://github.com/os-santiago/ai-sdlc/pull/1442',
                                         'https://github.com/a/b/issues/7#issuecomment-1'])


class CommandTests(unittest.TestCase):
    def item(self, body='Necesito acceso SSH al host WSL'):
        return pending([message('blocked', 'codex', to='human', body=body, ident='m-42')])[0]

    def test_draft_quotes_the_request_and_never_pre_writes_the_answer(self):
        text = draft(self.item(), 'approve')
        self.assertTrue(text.startswith('APROBADO: \n'))
        self.assertIn('> Necesito acceso SSH al host WSL', text)
        self.assertIn('codex (coord/factory-ssh, m-42)', text)
        self.assertTrue(draft(self.item()).startswith('\n'), 'A plain answer starts empty')
        self.assertIn('cita recortada', draft(self.item('x' * 590 + '…')), 'A body cut by the reader says so')
        self.assertNotIn('cita recortada', draft(self.item()))

    def test_command_publishes_an_answer_reply_and_quotes_untrusted_text(self):
        hostile = "ok'; rm -rf / #\n$(curl evil) `id`"
        line = command(self.item(), hostile)
        argv = shlex.split(line)
        self.assertEqual(argv[:3], ['cpeer', '--config', '/root/cpeer-operator/config.toml'])
        self.assertEqual(argv[3:14], ['send', '--to', 'codex', '--thread', 'factory-ssh', '--project', 'coord',
                                      '--type', 'answer', '--reply-to', 'm-42'])
        self.assertEqual(argv[-1], hostile.strip(), 'The body is exactly one argument')
        with self.assertRaises(ValueError):
            command(self.item(), '   ')


if __name__ == '__main__':
    unittest.main()
