import datetime as dt
import os
import tempfile
import unittest

from claude_trace import ClaudeTrace
from session_activity import Activity
from session_resources import ResourceLog, command_paths, patch_paths, sensitive


def stamp(second=0):
    return dt.datetime(2026, 11, 27, 12, 0, second, tzinfo=dt.timezone.utc)


class CommandPathTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.base = self.folder.name
        os.makedirs(self.path('src'))
        for name in ('src/app.py', 'README.md'):
            open(os.path.join(self.base, name), 'w').close()

    def tearDown(self):
        self.folder.cleanup()

    def path(self, relative):
        # Expected paths are normalised exactly like the reader's (native separators).
        return os.path.normpath(os.path.join(self.base, relative))

    def test_only_existing_paths_and_redirections_are_reported(self):
        found = dict(command_paths('cat README.md src/app.py "no such.txt" -n > out.log', self.base))
        self.assertEqual(found, {self.path('README.md'): 'read',
                                 self.path('src/app.py'): 'read',
                                 self.path('out.log'): 'write'})

    def test_verbs_classify_access_and_argument_lists_unwrap_shells(self):
        self.assertEqual(command_paths(['bash', '-lc', 'rg TODO src && rm README.md'], self.base),
                         [(self.path('src'), 'search'), (self.path('README.md'), 'write')])
        self.assertEqual(command_paths('python3 -m pytest src/app.py', self.base),
                         [(self.path('src/app.py'), 'run')])

    def test_urls_flags_and_relative_paths_without_base_are_ignored(self):
        self.assertEqual(command_paths('curl https://example.com/a.json -o-', self.base), [])
        self.assertEqual(command_paths('cat README.md', None), [])
        self.assertEqual(command_paths('echo "unterminated', self.base), [])

    @unittest.skipIf(os.name == 'nt', 'POSIX path fixtures; Windows uses native paths')
    def test_patch_headers(self):
        patch = '*** Begin Patch\n*** Update File: src/app.py\n@@\n*** Add File: new.txt\n*** End Patch'
        self.assertEqual(patch_paths(patch, '/w'), [('/w/src/app.py', 'write'), ('/w/new.txt', 'write')])


class ResourceLogTests(unittest.TestCase):
    def test_counts_dedupes_start_and_end_and_bounds_memory(self):
        log = ResourceLog(limit=3)
        log.touch('/w/a', 'read', stamp(0))
        log.touch('/w/a', 'read', stamp(1), outcome='error')
        log.touch('/w/a', 'write', stamp(5))
        item = log.items['/w/a']
        self.assertEqual((item['read'], item['write'], item['errors'], item['last_access']), (1, 1, 1, 'write'))
        for index, name in enumerate('bcd'):
            log.touch('/w/' + name, 'read', stamp(10 + index))
        self.assertEqual(set(log.items), {'/w/b', '/w/c', '/w/d'})
        self.assertEqual(log.summary()[0]['path'], '/w/d')

    @unittest.skipIf(os.name == 'nt', 'POSIX path fixtures; Windows uses native paths')
    def test_tools_web_and_mcp_identities_only(self):
        log = ResourceLog()
        log.set_cwd('/w')
        self.assertEqual(log.tool('Edit', {'file_path': 'src/x.py'}, stamp()), ['/w/src/x.py'])
        self.assertEqual(log.tool('Grep', {'pattern': 'secret'}, stamp()), ['/w'])
        self.assertEqual(log.tool('WebFetch', {'url': 'https://Docs.Example.com/path?q=token'}, stamp()),
                         ['web:docs.example.com'])
        self.assertEqual(log.tool('mcp__github__create_pr', {'body': 'x'}, stamp()), ['mcp:github'])
        self.assertEqual(log.tool('TodoWrite', {'todos': []}, stamp()), [])
        self.assertTrue(all('body' not in str(item) and 'q=token' not in str(item) for item in log.summary()))

    def test_sensitive_names(self):
        self.assertTrue(sensitive('/w/.env'))
        self.assertTrue(sensitive('/home/u/.ssh/id_rsa'))
        self.assertTrue(sensitive('/w/certs/server.pem'))
        self.assertFalse(sensitive('/w/src/environment.py'))


class ReaderIntegrationTests(unittest.TestCase):
    @unittest.skipIf(os.name == 'nt', 'POSIX path fixtures; Windows uses native paths')
    def test_codex_items_and_calls_feed_resources(self):
        activity = Activity()
        activity.observe({'type': 'session_meta', 'payload': {'cwd': '/w'}}, stamp(0))
        activity.observe({'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
            'type': 'FileChange', 'id': 'f1', 'status': 'completed', 'changes': {'/w/src/a.py': {}, 'b.md': {}}}}}, stamp(1))
        activity.observe({'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {
            'type': 'CommandExecution', 'id': 'c1', 'command': 'true', 'cwd': '/w', 'exit_code': 1,
            'parsed_cmd': [{'type': 'read', 'cmd': 'cat', 'name': 'c.py', 'path': 'src/c.py'}]}}}, stamp(2))
        activity.observe({'type': 'response_item', 'payload': {'type': 'custom_tool_call', 'name': 'apply_patch',
            'input': '*** Begin Patch\n*** Update File: d.py\n*** End Patch'}}, stamp(3))
        resources = {item['path']: item for item in activity.summary()['resources']}
        self.assertEqual(set(resources), {'/w/src/a.py', '/w/b.md', '/w/src/c.py', '/w/d.py'})
        self.assertEqual(resources['/w/src/c.py']['errors'], 1)
        self.assertEqual(resources['/w/d.py']['write'], 1)

    @unittest.skipIf(os.name == 'nt', 'POSIX path fixtures; Windows uses native paths')
    def test_claude_tool_results_mark_errors(self):
        trace = ClaudeTrace('/nonexistent', 's')
        base = {'sessionId': 's', 'cwd': '/w', 'timestamp': '2026-11-27T12:00:00Z'}
        trace.observe(dict(base, type='user', uuid='u1', message={'content': 'Arregla el bug'}))
        trace.observe(dict(base, type='assistant', uuid='a1', message={'content': [
            {'type': 'tool_use', 'id': 't1', 'name': 'Read', 'input': {'file_path': '/w/x.py'}},
            {'type': 'tool_use', 'id': 't2', 'name': 'Edit', 'input': {'file_path': 'y.py'}}]}))
        trace.observe(dict(base, type='user', uuid='u2', message={'content': [
            {'type': 'tool_result', 'tool_use_id': 't2', 'is_error': True}]}))
        resources = {item['path']: item for item in trace.activity.summary()['resources']}
        self.assertEqual(resources['/w/x.py']['read'], 1)
        self.assertEqual((resources['/w/y.py']['write'], resources['/w/y.py']['errors']), (1, 1))


if __name__ == '__main__':
    unittest.main()
