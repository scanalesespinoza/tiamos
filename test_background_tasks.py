import datetime as dt
import json
import os
import tempfile
import time
import unittest

from avatar_personality import Notices
from claude_trace import ClaudeTrace
from observatory import EventFeed, condition
from session_details import compact_caption, details_text
from session_status import background_text, status_code

STAMP = '2026-12-01T12:00:{:02d}Z'


def at(second):
    return STAMP.format(second)


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.trace = ClaudeTrace(os.path.join(self.folder.name, 's.jsonl'), 's')
        self.second = 0

    def tearDown(self):
        self.folder.cleanup()

    def record(self, **values):
        self.second += 1
        self.trace.observe(dict({'sessionId': 's', 'timestamp': at(self.second), 'uuid': f'u{self.second}'}, **values))

    def launch(self, tool_id, name, inputs, result, text):
        self.record(type='assistant', message={'content': [{'type': 'tool_use', 'id': tool_id, 'name': name, 'input': inputs}]})
        self.record(type='user', toolUseResult=result,
                    message={'content': [{'type': 'tool_result', 'tool_use_id': tool_id, 'content': text}]})

    def tasks(self):
        return self.trace.activity.background.tasks

    def notify(self, task_id, status='completed', via='user'):
        text = f'<task-notification>\n<task-id>{task_id}</task-id>\n<status>{status}</status>\n<summary>x</summary>\n</task-notification>'
        if via == 'user':
            self.record(type='user', origin={'kind': 'task-notification'}, message={'role': 'user', 'content': text})
        elif via == 'queue':
            self.record(type='queue-operation', operation='enqueue', content=text)
        else:
            self.record(type='attachment', attachment={'type': 'queued_command', 'prompt': text})

    def test_async_agents_shells_and_monitors_until_their_notices(self):
        self.record(type='user', message={'content': 'Revisa el repositorio'})
        self.launch('t1', 'Agent', {'description': 'Revisar seguridad', 'prompt': 'p', 'run_in_background': True},
                    {'agentId': 'a1b2c3d4e5', 'isAsync': True, 'status': 'async_launched'}, 'Async agent launched successfully.')
        self.launch('t2', 'Bash', {'command': 'make', 'run_in_background': True, 'description': 'Compilar'},
                    {'backgroundTaskId': 'bshell1', 'stdout': ''}, 'Command running in background with ID: bshell1')
        self.launch('t3', 'Monitor', {'command': 'tail', 'description': 'Vigilar CI', 'timeout_ms': 600000},
                    None, 'Monitor started (task bmon1, expires in 10m)')
        self.launch('t4', 'Agent', {'description': 'Síncrono', 'prompt': 'p'}, {'status': 'completed'}, 'Listo')
        self.assertEqual({k: v['kind'] for k, v in self.tasks().items()},
                         {'a1b2c3d4e5': 'agent', 'bshell1': 'shell', 'bmon1': 'monitor'})
        self.assertEqual(self.tasks()['a1b2c3d4e5']['description'], 'Revisar seguridad')
        self.record(type='assistant', message={'content': [{'type': 'text', 'text': 'Esperando'}], 'stop_reason': 'end_turn'})
        self.notify('a1b2c3d4e5', via='queue')
        self.notify('bshell1', 'failed', via='attachment')
        self.assertEqual(set(self.tasks()), {'bmon1'})
        self.notify('bmon1', 'running')
        self.assertIn('bmon1', self.tasks(), 'A monitor event is activity, not completion')
        self.assertEqual(self.trace.activity.phase, 'Revisando una tarea en segundo plano')
        self.assertEqual(self.trace.activity.objective, 'Revisa el repositorio', 'A notice is not the objective')

    def test_resume_uses_the_full_identifier_and_stop_ends_a_task(self):
        self.launch('t1', 'Agent', {'description': 'Auditar', 'prompt': 'p'},
                    {'agentId': 'abcdef0123456789', 'isAsync': True, 'status': 'async_launched'}, 'Async agent launched')
        self.notify('abcdef0123456789')
        self.assertEqual(self.tasks(), {})
        self.launch('t2', 'SendMessage', {'to': 'abcdef', 'message': 'sigue'}, None,
                    json.dumps({'success': True, 'message': 'Resuming agent abcdef', 'agentId': 'abcdef0123456789'}))
        self.assertEqual(self.tasks()['abcdef0123456789']['description'], 'Auditar', 'Resumed agents keep their name')
        self.launch('t3', 'SendMessage', {'to': 'abcdef'}, None, 'Resuming agent abcdef')
        self.assertEqual(set(self.tasks()), {'abcdef0123456789'}, 'A short name maps to the known agent')
        self.launch('t4', 'TaskStop', {'task_id': 'abcdef0123456789'}, None, 'Successfully stopped task')
        self.assertEqual(self.tasks(), {})

    def test_batched_notices_and_failed_launches(self):
        for index in range(2):
            self.launch(f't{index}', 'Agent', {'description': f'A{index}'},
                        {'agentId': f'agent{index}', 'isAsync': True, 'status': 'async_launched'}, 'Async agent launched')
        self.record(type='assistant', message={'content': [{'type': 'tool_use', 'id': 'bad', 'name': 'Agent', 'input': {}}]})
        self.record(type='user', message={'content': [{'type': 'tool_result', 'tool_use_id': 'bad', 'is_error': True,
                                                       'content': 'Cannot create agent worktree'}]})
        batch = ''.join(f'<task-notification><task-id>agent{index}</task-id><status>completed</status></task-notification>'
                        for index in range(2))
        self.record(type='attachment', attachment={'type': 'queued_command', 'prompt': batch})
        self.assertEqual(self.tasks(), {})

    def test_summary_uses_subagent_transcripts_and_drops_stale_tasks(self):
        background = self.trace.activity.background
        self.launch('t1', 'Agent', {'description': 'Largo'}, {'agentId': 'live', 'isAsync': True,
                                                               'status': 'async_launched'}, 'Async agent launched')
        self.launch('t2', 'Agent', {'description': 'Perdido'}, {'agentId': 'lost', 'isAsync': True,
                                                                 'status': 'async_launched'}, 'Async agent launched')
        launched = background.tasks['live']['started_at']
        os.makedirs(background.folder)
        transcript = os.path.join(background.folder, 'agent-live.jsonl')
        open(transcript, 'w').close()
        os.utime(transcript, (launched + 3500, launched + 3500))
        summary = background.summary(now=launched + 3600)
        self.assertEqual((summary['running'], summary['agents']), (1, 1), 'Only the agent still writing counts')
        self.assertEqual(summary['items'][0]['description'], 'Largo')
        self.assertEqual(summary['updated_at'], launched + 3500)
        self.assertEqual(background.summary(now=launched + 9000), {})


def chat(state='sleeping', running=0, **activity):
    background = {'running': running, 'agents': running, 'shells': 0, 'workflows': 0, 'monitors': 0,
                  'updated_at': activity.pop('background_at', None), 'items': []} if running else {}
    return {'id': 'c', 'title': 'Orquestador', 'state': state, 'terminal': {'live': True},
            'activity': {'phase': 'Turno finalizado', 'finished_at': 100, 'last_completed_at': 100,
                         'background': background, **activity}}


class StatusTests(unittest.TestCase):
    def test_delegated_instead_of_finished_while_tasks_run(self):
        self.assertEqual(status_code(chat(running=2)), 'delegated')
        self.assertEqual(status_code(chat()), 'completed')
        self.assertEqual(status_code(dict(chat(running=2), terminal={'live': False})), 'closed')
        self.assertEqual(status_code(chat('working', running=2, phase='Edición de archivos')), 'working')
        self.assertEqual(background_text(chat(running=3)), '3 subagentes en curso')
        self.assertEqual(compact_caption(chat(running=3)), '3 tareas en curso')
        self.assertEqual(compact_caption(chat(running=1), full=False), 'Delegó · 1')
        self.assertIn('En segundo plano · 1 subagente en curso', details_text(chat(running=1), now=200)['activity'])

    def test_quiet_check_counts_subagent_activity(self):
        busy = chat(running=2, updated_at=100, background_at=990)
        self.assertEqual(condition(busy, now=1000)[:2], ('delegated', 'active'))
        self.assertTrue(condition(busy, now=1000)[2].startswith('Delegó: 2 subagentes'))
        silent = chat(running=2, updated_at=100, background_at=200)
        self.assertEqual(condition(silent, now=1000)[0], 'quiet')

    def test_no_result_notice_until_delegated_work_ends(self):
        notices = Notices({})
        notices.observe([], 0)
        notices.observe([chat(running=1)], 101)
        self.assertFalse(notices.pending('c'))
        notices.observe([chat(phase='Turno finalizado', finished_at=300, last_completed_at=300)], 301)
        self.assertTrue(notices.pending('c'))

    def test_event_feed_reports_delegation_and_completions(self):
        feed = EventFeed()
        feed.observe([chat()], now=10)
        feed.observe([chat(running=3)], now=11)
        feed.observe([chat(running=1)], now=12)
        texts = [event['text'] for event in feed.events][-3:]
        self.assertIn('Delegó 3 tareas en segundo plano · 3 en curso', texts)
        self.assertIn('2 tareas en segundo plano terminaron · quedan 1', texts)


if __name__ == '__main__':
    unittest.main()
