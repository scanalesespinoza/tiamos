import asyncio
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

import peer_network
from peer_network import PeerNetwork, agents_view, issue_status, rejected_count, text, validate

NOW = 1_800_000_000.0


def iso(seconds_ago):
    import datetime as dt
    return dt.datetime.fromtimestamp(NOW - seconds_ago, dt.timezone.utc).isoformat().replace('+00:00', 'Z')


def message(kind, sender, to='*', thread='ai-sdlc-7', project='ai-sdlc', ago=60, refs=(), **extra):
    return dict({'id': f'{kind}-{sender}-{ago}', 'ts': iso(ago), 'seq': int(NOW - ago), 'from': sender, 'to': to,
                 'project': project, 'thread': thread, 'type': kind, 'body': 'texto', 'refs': list(refs)}, **extra)


def snapshot(**extra):
    return dict({'v': 1, 'status': 'ok', 'identity': 'tiamos', 'role': 'observer',
                 'agents': ['claude', 'codex', 'human'], 'presence': [], 'messages': [], 'handoffs': {},
                 'decisions': {}, 'threads': 1, 'rejected': None}, **extra)


class ValidationTests(unittest.TestCase):
    def test_untrusted_text_is_inert_and_bounded(self):
        self.assertEqual(text('a\x1b[31mb‮c', 20), 'a�[31mb�c')
        self.assertEqual(text('uno\ndos', 20), 'uno dos', 'Single-line fields never break lines')
        self.assertEqual(text('uno\ndos', 20, multiline=True), 'uno\ndos')
        self.assertEqual(len(text('x' * 1000, 50)), 50)

    def test_malformed_items_are_dropped_not_fatal(self):
        raw = snapshot(messages=[message('note', 'claude'), {'type': 'note'}, 'texto', message('evil', 'codex'),
                                 message('note', 'bad name!')],
                       presence=[{'agent': 'codex', 'status': 'rm -rf', 'ts': iso(10)}, ['x']],
                       agents=['claude', 5, 'a b'])
        clean = validate(raw, NOW)
        self.assertEqual([m['from'] for m in clean['messages']], ['claude'])
        self.assertEqual(clean['presence'][0]['status'], 'idle', 'Unknown states are not invented')
        self.assertEqual(clean['agents'], ['claude'])
        self.assertIsNone(validate({'v': 2, 'status': 'ok'}, NOW))
        self.assertIsNone(validate(['not', 'a', 'dict'], NOW))
        self.assertEqual(validate({'v': 1, 'status': 'error', 'error': 'TimeoutError'}, NOW)['error'], 'TimeoutError')

    def test_rejected_summary_becomes_a_count(self):
        self.assertEqual(rejected_count('ignored 14 item(s) that failed verification: 14 bad signature'), 14)
        self.assertEqual(rejected_count(None), 0)


class AgentTests(unittest.TestCase):
    def test_states_from_presence_messages_or_nothing(self):
        clean = validate(snapshot(
            presence=[{'agent': 'codex', 'status': 'blocked', 'project': 'ai-sdlc', 'note': 'espero CI', 'ts': iso(60)},
                      {'agent': 'antigravity', 'status': 'working', 'ts': iso(3600)}],
            messages=[message('note', 'claude', ago=120), message('ack', 'antigravity', ago=7200)]), NOW)
        agents = {a['agent']: a for a in agents_view(clean, NOW)}
        self.assertEqual(agents['codex']['state'], 'blocked')
        self.assertEqual(agents['codex']['note'], 'espero CI')
        self.assertEqual(agents['claude']['state'], 'messaging', 'A recent verified message proves activity')
        self.assertEqual(agents['antigravity']['state'], 'offline', 'Expired presence and old messages')
        self.assertEqual(agents['human']['state'], 'unknown')
        self.assertNotIn('tiamos', agents, 'The observer itself is not a participant')
        self.assertEqual(agents_view(None, NOW), [])


class IssueTests(unittest.TestCase):
    def test_lifecycle_with_and_without_verdict(self):
        pull = 'https://github.com/os-santiago/ai-sdlc/pull/12'
        steps = [message('claim', 'codex', ago=500), message('question', 'codex', 'claude', ago=400),
                 message('answer', 'claude', 'codex', ago=350),
                 message('review-request', 'codex', 'claude', ago=300, refs=[pull]),
                 message('review-result', 'claude', 'codex', ago=200)]
        issue, = issue_status(validate(snapshot(messages=steps), NOW)['messages'])
        self.assertEqual((issue['state'], issue['owner'], issue['reviewer']), ('revisado', 'codex', 'claude'))
        self.assertEqual((issue['verdict'], issue['pull'], issue['pending_question']),
                         ('resultado recibido', pull, False), 'Without a verdict only "result received"')
        steps.append(message('review-result', 'claude', 'codex', ago=100, verdict='changes-requested'))
        steps.append(message('release', 'codex', ago=50))
        issue, = issue_status(validate(snapshot(messages=steps), NOW)['messages'])
        self.assertEqual((issue['state'], issue['owner']), ('liberado', ''))
        self.assertEqual(issue['verdict'], 'changes-requested')

    def test_only_issue_threads_count(self):
        items = [message('note', 'codex', thread='contributor-batch-1406'),
                 message('note', 'codex', thread='coord-bootstrap', project='coord'),
                 message('review-request', 'claude', 'codex', thread='tiamos-109', project='coord',
                         refs=['https://github.com/scanalesespinoza/tiamos/pull/109'])]
        threads = [i['thread'] for i in issue_status(validate(snapshot(messages=items), NOW)['messages'])]
        self.assertEqual(threads, ['tiamos-109'])


FAKE_BRIDGE = '''
import json, sys, time
mode = sys.argv[1]
if mode == "malformed":
    for bad in ({"v": 1, "status": "ok", "presence": 5}, {"v": 1, "status": "ok", "messages": {}},
                {"v": 1, "status": "ok", "handoffs": [1]}, {"v": 1, "status": "ok", "agents": 3},
                {"v": 1, "status": "ok", "messages": [{"type": "note", "from": "codex", "refs": 5}]}):
        print(json.dumps(bad), flush=True)
    mode = "ok"
if mode == "exit":
    print(json.dumps({"v": 1, "status": "error", "error": "Boom"}), flush=True)
    sys.exit(1)
if mode == "ok":
    print(json.dumps({"v": 1, "status": "ok", "identity": "tiamos", "role": "observer", "agents": ["claude"],
                      "presence": [], "messages": [], "handoffs": {}, "decisions": {}, "threads": 0}), flush=True)
elif mode == "error":
    print(json.dumps({"v": 1, "status": "error", "error": "ConnectionRefusedError"}), flush=True)
print("not json", flush=True)
time.sleep(30)
'''


class SupervisionTests(unittest.TestCase):
    def network(self, mode, backoff=5.0):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = Path(folder.name) / 'config.toml'
        config.write_text('role = "observer"\n')
        bridge = Path(folder.name) / 'bridge.py'
        bridge.write_text(FAKE_BRIDGE.replace('sys.argv[1]', repr(mode)))
        network = PeerNetwork(config=config, python=sys.executable, bridge=bridge, backoff=backoff)
        self.addCleanup(network.close)
        return network

    def wait(self, network, predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not predicate(network):
            time.sleep(.05)

    def test_disabled_without_configuration_starts_nothing(self):
        network = PeerNetwork(config='/nonexistent/config.toml', python=sys.executable)
        self.assertFalse(network.start())
        self.assertEqual(network.status()['state'], 'disabled')

    def test_snapshot_status_and_stale_data(self):
        network = self.network('ok')
        self.assertTrue(network.start())
        self.wait(network, lambda n: n.snapshot)
        self.assertEqual(network.status()['state'], 'ok')
        self.assertIn('tiamos (observer)', network.status()['text'])
        self.assertEqual(network.status(now=network.last_ok + 200)['state'], 'ok', 'Idle heartbeats can be 2 min apart')
        self.assertEqual(network.status(now=network.last_ok + 400)['state'], 'stale')

    def test_reader_survives_malformed_snapshots(self):
        network = self.network('malformed')
        network.start()
        self.wait(network, lambda n: n.snapshot)
        self.assertEqual(network.status()['state'], 'ok', 'Bad containers are skipped, not fatal')

    def test_a_dead_helper_is_restarted_with_backoff(self):
        network = self.network('exit', backoff=0.05)
        network.start()
        self.wait(network, lambda n: n.restarts >= 2)
        self.assertGreaterEqual(network.restarts, 2)
        self.assertIn('Boom', network.status()['text'])

    def test_helper_environment_is_an_allowlist(self):
        network = self.network('ok')
        previous = {key: os.environ.get(key) for key in ('GH_TOKEN', 'SSH_AUTH_SOCK', 'LC_ALL')}
        os.environ.update(GH_TOKEN='secret', SSH_AUTH_SOCK='/tmp/agent', LC_ALL='C.UTF-8')
        try:
            env = network.environment()
        finally:
            for key, value in previous.items():
                os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
        self.assertNotIn('GH_TOKEN', env)
        self.assertNotIn('SSH_AUTH_SOCK', env)
        self.assertEqual(env['LC_ALL'], 'C.UTF-8')
        self.assertEqual(env['CPEER_CONFIG'], str(network.config))

    def test_hub_errors_are_reported_and_garbage_ignored(self):
        network = self.network('error')
        network.start()
        self.wait(network, lambda n: n.error)
        self.assertEqual(network.status()['state'], 'error')
        self.assertIn('ConnectionRefusedError', network.status()['text'])
        network.close()
        self.assertIsNone(network.process)


class BridgeTests(unittest.TestCase):
    """The helper runs in another environment; test its pure parts with a stand-in library."""

    def setUp(self):
        fake = types.ModuleType('context_peer')
        fake.textsafe = types.SimpleNamespace(neutralize=lambda text, multiline=True: text.replace('\x1b', '\\x1b'))
        fake.client = types.SimpleNamespace(STREAM='CPEER_MSG')
        self.modules = {'context_peer': fake, 'context_peer.textsafe': fake.textsafe,
                        'context_peer.client': fake.client}
        self.saved = {name: sys.modules.get(name) for name in self.modules}
        sys.modules.update(self.modules)
        import context_peer_bridge
        self.bridge = context_peer_bridge

    def tearDown(self):
        for name, module in self.saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def test_both_subject_formats_are_counted_per_thread(self):
        subjects = {'cpeer.msg.ai-sdlc.ai-sdlc-7.codex': 2,           # format 1: ...<from>
                    'cpeer.msg.ai-sdlc.ai-sdlc-7.claude.codex': 3,    # format 2: ...<from>.<to>
                    'cpeer.msg.coord.wake.claude._all': 1, 'cpeer.msg.bad': 9}

        class JetStream:
            async def stream_info(self, name, subjects_filter=None):
                return types.SimpleNamespace(state=types.SimpleNamespace(subjects=subjects))

        reader = self.bridge.Reader(types.SimpleNamespace(js=JetStream()), types.SimpleNamespace())
        counts = asyncio.run(reader.thread_counts())
        self.assertEqual(counts, {('ai-sdlc', 'ai-sdlc-7'): 5, ('coord', 'wake'): 1})

    def test_crafted_subjects_and_failing_threads_never_blind_the_view(self):
        subjects = {'cpeer.msg._x.t.a': 50, 'cpeer.msg.p.bad thread.a': 40,     # refused by the library rule
                    'cpeer.msg.ai-sdlc.ai-sdlc-7.codex': 2, 'cpeer.msg.coord.junk.mallory': 9}

        class JetStream:
            async def stream_info(self, name, subjects_filter=None):
                return types.SimpleNamespace(state=types.SimpleNamespace(subjects=subjects))

        class Peer:
            js = JetStream()

            async def thread(self, project, thread):
                if thread == 'junk':
                    raise ValueError('unverifiable')
                return [{'id': 'm1', 'ts': '2026-12-18T10:00:00Z', '_seq': 1, 'from': 'codex', 'to': 'claude',
                         'project': project, 'thread': thread, 'type': 'note', 'body': 'hola', 'refs': []}]

            async def presence_list(self):
                return []

            async def handoff_latest(self, project):
                raise LookupError

            async def decision_list(self, project):
                return []

            def rejected_summary(self):
                return None

        reader = self.bridge.Reader(Peer(), types.SimpleNamespace(agent='tiamos', role='observer',
                                                                  trusted_keys='/nonexistent'))
        snapshot = asyncio.run(reader.snapshot())
        self.assertEqual(snapshot['status'], 'ok')
        self.assertEqual([m['thread'] for m in snapshot['messages']], ['ai-sdlc-7'])
        self.assertEqual(snapshot['threads'], 2, 'Subjects the library would refuse are skipped')
        self.assertEqual(list(asyncio.run(reader.thread_counts()))[0], ('ai-sdlc', 'ai-sdlc-7'),
                         'Threads with verified messages rank before junk')

    def test_records_are_neutralised_and_bounded(self):
        record = self.bridge.message_record({'id': 'm1', 'ts': '2026-12-18T10:00:00Z', '_seq': 4, 'from': 'codex',
                                             'to': '_all', 'project': 'p', 'thread': 't', 'type': 'note',
                                             'body': 'a\x1b[2J' + 'x' * 2000, 'refs': ['r'] * 20,
                                             'verdict': 'approve'})
        self.assertNotIn('\x1b', record['body'])
        self.assertLessEqual(len(record['body']), self.bridge.MAX_BODY)
        self.assertEqual(len(record['refs']), self.bridge.MAX_REFS)
        self.assertEqual(record['verdict'], 'approve')

    def test_trusted_identities_are_names_only(self):
        with tempfile.NamedTemporaryFile('w', suffix='.toml', delete=False) as stream:
            stream.write('human = "ed25519:AAAA"\nclaude = "ed25519:BBBB"\n')
        self.addCleanup(os.unlink, stream.name)
        self.assertEqual(self.bridge.trusted_identities(stream.name), ['claude', 'human'])
        self.assertEqual(self.bridge.trusted_identities('/nonexistent'), [])


if __name__ == '__main__':
    unittest.main()


class InstallerTests(unittest.TestCase):
    def test_writer_bundles_are_refused_before_anything_is_installed(self):
        import importlib.util
        import io
        import tarfile
        spec = importlib.util.spec_from_file_location('install_context_peer', Path(__file__).parent / 'scripts' / 'install_context_peer.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)

        def bundle(manifest):
            path = Path(folder.name) / f"b{len(list(Path(folder.name).iterdir()))}.tar"
            with tarfile.open(path, 'w') as tar:
                data = json.dumps(manifest).encode()
                info = tarfile.TarInfo('manifest.json')
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            return path

        self.assertEqual(installer.bundle_role(bundle({'format': 1, 'role': 'observer'})), 'observer')
        self.assertIsNone(installer.bundle_role(bundle({'format': 1})), 'A signing agent bundle has no role')
        broken = Path(folder.name) / 'broken.tar'
        broken.write_bytes(b'not a tar')
        self.assertIsNone(installer.bundle_role(broken))

    @unittest.skipUnless(os.name == 'posix' and hasattr(os, 'getuid') and os.getuid() != 0, 'desktop user only')
    def test_upgrade_client_needs_an_existing_install_and_never_a_bundle(self):
        import importlib.util
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('install_context_peer', Path(__file__).parent / 'scripts' / 'install_context_peer.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        calls = []
        with patch.object(installer, 'VENV', Path(folder.name) / 'venv'), \
             patch.object(installer, 'CONFIG_DIR', Path(folder.name) / 'cfg'), \
             patch.object(installer, 'install_client', calls.append), \
             patch('sys.argv', ['install', '--upgrade-client']):
            with self.assertRaises(SystemExit):
                installer.main()
            (Path(folder.name) / 'venv/bin').mkdir(parents=True)
            (Path(folder.name) / 'venv/bin/python').write_text('')
            (Path(folder.name) / 'cfg').mkdir()
            (Path(folder.name) / 'cfg/config.toml').write_text('role = "observer"\n')
            installer.main()
        self.assertEqual(calls, [installer.CONTEXT_PEER])
        with patch.object(installer, 'VENV', Path(folder.name) / 'venv'), \
             patch.object(installer, 'CONFIG_DIR', Path(folder.name) / 'cfg'), \
             patch.object(installer, 'install_client', calls.append), \
             patch('sys.argv', ['install', '--upgrade-client', '--bundle', 'b.tar', '--delete-bundle']), \
             patch('sys.stderr'):
            with self.assertRaises(SystemExit):
                installer.main()
        self.assertEqual(len(calls), 1, 'Bundle options are refused, never ignored')

    def test_the_pinned_commit_is_verified_after_installing(self):
        import importlib.util
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('install_context_peer', Path(__file__).parent / 'scripts' / 'install_context_peer.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        commit = installer.pinned_commit(installer.CONTEXT_PEER)
        self.assertEqual(len(commit), 40)
        self.assertIsNone(installer.pinned_commit('git+https://example/x@main'))
        runs = []
        with patch.object(installer.subprocess, 'run', lambda argv, **kw: runs.append(argv)), \
             patch.object(installer, 'installed_commit', return_value='0' * 40):
            with self.assertRaises(SystemExit):
                installer.install_client(installer.CONTEXT_PEER)  # pip kept an older commit
        self.assertIn('--force-reinstall', runs[0], 'Same-version commits need a forced reinstall')
        with patch.object(installer.subprocess, 'run', lambda argv, **kw: None), \
             patch.object(installer, 'installed_commit', return_value=commit):
            installer.install_client(installer.CONTEXT_PEER)


class ChangeDrivenPollingTests(unittest.TestCase):
    def setUp(self):
        fake = types.ModuleType('context_peer')
        fake.textsafe = types.SimpleNamespace(neutralize=lambda text, multiline=True: text)
        fake.client = types.SimpleNamespace(STREAM='CPEER_MSG')
        self.saved = {name: sys.modules.get(name) for name in ('context_peer', 'context_peer.textsafe', 'context_peer.client')}
        sys.modules.update({'context_peer': fake, 'context_peer.textsafe': fake.textsafe, 'context_peer.client': fake.client})
        import context_peer_bridge
        self.bridge = context_peer_bridge

    def tearDown(self):
        for name, module in self.saved.items():
            sys.modules.pop(name, None) if module is None else sys.modules.__setitem__(name, module)

    def test_intervals_back_off_while_idle_with_jitter(self):
        interval = self.bridge.next_interval
        self.assertEqual([round(interval(n, rng=lambda: .5)) for n in range(5)], [10, 30, 60, 120, 120])
        self.assertAlmostEqual(interval(0, rng=lambda: 0), 9.0)
        self.assertAlmostEqual(interval(3, rng=lambda: 1), 132.0)

    def test_unchanged_sequences_cost_three_requests_and_emit_a_heartbeat(self):
        calls = []
        sequences = {'CPEER_MSG': [1, 10], 'KV_CPEER_PRESENCE': [1, 5], 'KV_CPEER_LOG': [1, 2]}

        class JetStream:
            async def stream_info(self, name, subjects_filter=None):
                calls.append(('info', name, subjects_filter))
                state = types.SimpleNamespace(first_seq=sequences[name][0], last_seq=sequences[name][1],
                                              subjects={'cpeer.msg.ai-sdlc.ai-sdlc-7.codex': sequences['CPEER_MSG'][1]})
                return types.SimpleNamespace(state=state)

        class Peer:
            js = JetStream()

            async def presence_list(self):
                calls.append(('presence',))
                return []

            async def thread(self, project, thread):
                calls.append(('thread', thread))
                return [{'id': 'm1', 'ts': '2026-12-18T10:00:00Z', '_seq': 1, 'from': 'codex', 'to': 'claude',
                         'project': project, 'thread': thread, 'type': 'note', 'body': 'hola', 'refs': []}]

            async def handoff_latest(self, project):
                calls.append(('handoff', project))
                raise LookupError

            async def decision_list(self, project):
                calls.append(('decisions', project))
                return []

            def rejected_summary(self):
                return None

        reader = self.bridge.Reader(Peer(), types.SimpleNamespace(agent='tiamos', role='observer', trusted_keys='/x'))
        first = asyncio.run(reader.cycle())
        self.assertEqual(first['status'], 'ok')
        self.assertNotIn('unchanged', first)
        calls.clear()
        second = asyncio.run(reader.cycle())
        self.assertTrue(second['unchanged'])
        self.assertEqual(calls, [('info', name, None) for name in self.bridge.SOURCES], 'Only the three sequence reads')
        calls.clear()
        sequences['KV_CPEER_PRESENCE'][1] = 6
        third = asyncio.run(reader.cycle())
        self.assertEqual([c[0] for c in calls].count('presence'), 1)
        self.assertNotIn('thread', [c[0] for c in calls], 'Unchanged messages are not re-read')
        self.assertNotIn('handoff', [c[0] for c in calls], 'An unchanged log is not re-read')
        self.assertEqual(third['messages'][0]['thread'], 'ai-sdlc-7', 'The cached messages stay in the snapshot')


class HeartbeatTests(unittest.TestCase):
    def test_heartbeat_refreshes_age_without_replacing_the_snapshot(self):
        self.assertEqual(validate({'v': 1, 'status': 'ok', 'unchanged': True, 'ts': 1}, NOW)['status'], 'heartbeat')
        network = PeerNetwork(config='/nonexistent', python=sys.executable)
        network.snapshot, network.last_ok = validate(snapshot(), NOW - 400), NOW - 400
        self.assertEqual(peer_network.STALE_AFTER, 300)

class HostsAndActivityTests(unittest.TestCase):
    def test_activity_mode_prefers_presence_then_messages(self):
        from peer_network import activity_mode
        self.assertEqual(activity_mode('working', None, NOW), ('working', 'presencia'))
        self.assertEqual(activity_mode('listening', None, NOW), ('waiting', 'presencia'))
        self.assertEqual(activity_mode('blocked', None, NOW), ('blocked', 'presencia'))
        self.assertEqual(activity_mode('messaging', NOW - 60, NOW), ('working', 'según mensajes'))
        self.assertEqual(activity_mode('messaging', NOW - 600, NOW), ('waiting', 'según mensajes'))
        self.assertEqual(activity_mode('offline', NOW - 3600, NOW), ('offline', ''))

    def test_activity_strip_buckets_sent_and_received(self):
        from peer_network import activity_strip
        clean = validate(snapshot(messages=[message('note', 'codex', 'claude', ago=100),
                                            message('note', 'claude', 'codex', ago=200),
                                            message('note', 'claude', '_all', ago=7000),
                                            message('note', 'claude', 'codex', ago=9000)]), NOW)
        sent, received = activity_strip(clean['messages'], 'codex', NOW, window=7200, buckets=24)
        self.assertEqual((sum(sent), sum(received)), (1, 2), 'Broadcasts count as received; old ones are out')
        self.assertEqual(sent[-1], 1)

    def test_local_instances_by_provider_and_state(self):
        from peer_network import local_instances
        def chat(provider, state='working', phase='Edición de archivos', live=True, **activity):
            return {'provider': provider, 'state': state, 'terminal': {'live': live},
                    'activity': dict(phase=phase, **activity)}
        counts = local_instances([chat('claude'), chat('claude', phase='Esperando intervención'),
                                  chat('claude', 'sleeping', 'Turno finalizado', finished_at=5),
                                  chat('claude', 'sleeping', live=False), chat('codex', 'unknown')])
        self.assertEqual(counts['claude']['total'], 3, 'A closed CLI is not running')
        self.assertEqual(counts['claude']['states'], ['working', 'input', 'waiting'])
        self.assertEqual(counts['codex']['unknown'], 1)

    def test_per_instance_presence_groups_hosts_and_picks_the_most_active(self):
        entries = [{'agent': 'codex', 'instance': f'{i:08x}', 'host': 'wsl-box', 'status': 'listening',
                    'ts': iso(30 + i)} for i in range(20)]
        entries.append({'agent': 'codex', 'instance': 'abcdef01', 'host': 'laptop', 'status': 'working', 'ts': iso(400)})
        entries.append({'agent': 'claude', 'status': 'idle', 'ts': iso(60)})  # single-key form, no host
        entries.append({'agent': 'claude', 'instance': 'deadbeef', 'host': 'bad host!', 'status': 'working',
                        'ts': iso(30)})
        agents = {a['agent']: a for a in agents_view(validate(snapshot(presence=entries), NOW), NOW)}
        self.assertEqual(agents['codex']['state'], 'working', 'Any working instance makes the agent working')
        self.assertEqual(agents['codex']['instances'], 16, 'Instances are capped, newest first')
        self.assertEqual(agents['codex']['hosts'], ['wsl-box'], 'The older instance beyond the cap is dropped')
        self.assertEqual(agents['claude']['hosts'], [], 'An invalid host label is not shown')
        self.assertEqual(agents['claude']['instances'], 1)


class AuditFindingsTests(unittest.TestCase):
    def agents(self, entries, messages=()):
        return {a['agent']: a for a in agents_view(validate(snapshot(presence=entries, messages=list(messages)), NOW), NOW)}

    def test_counts_are_per_host_not_per_agent(self):
        entries = [{'agent': 'codex', 'instance': f'{i:08x}', 'host': 'wsl', 'status': 'listening', 'ts': iso(10 + i)}
                   for i in range(3)]
        entries.append({'agent': 'codex', 'instance': 'abcdef01', 'host': 'laptop', 'status': 'working', 'ts': iso(5)})
        codex = self.agents(entries)['codex']
        self.assertEqual(codex['instances'], 4)
        self.assertEqual(codex['host_counts'], {'wsl': 3, 'laptop': 1})

    def test_host_and_instance_must_match_the_agreed_form(self):
        entries = [{'agent': 'codex', 'instance': 'abcdef01', 'host': 'h' * 33, 'status': 'idle', 'ts': iso(5)},
                   {'agent': 'codex', 'instance': 'ABCDEF02', 'host': 'ok', 'status': 'idle', 'ts': iso(6)},
                   {'agent': 'codex', 'instance': '*', 'host': '*', 'status': 'idle', 'ts': iso(7)},
                   {'agent': 'codex', 'instance': 'abcdef03', 'host': 'hóst', 'status': 'idle', 'ts': iso(8)}]
        codex = self.agents(entries)['codex']
        self.assertEqual(codex['instances'], 2, 'Only 8-lowercase-hex instance ids count')
        self.assertEqual(codex['host_counts'], {}, 'Over-long, wildcard and non-ASCII host labels are not shown')

    def test_duplicate_instance_entries_cannot_evict_a_real_instance(self):
        entries = [{'agent': 'codex', 'instance': 'aaaaaaaa', 'host': 'h1', 'status': 'idle', 'ts': iso(5 + i)}
                   for i in range(20)]
        entries.append({'agent': 'codex', 'instance': 'bbbbbbbb', 'host': 'h2', 'status': 'idle', 'ts': iso(100)})
        self.assertEqual(self.agents(entries)['codex']['host_counts'], {'h1': 1, 'h2': 1})

    def test_future_timestamps_are_not_fresh(self):
        entries = [{'agent': 'codex', 'status': 'working', 'ts': iso(-365 * 86400)},
                   {'agent': 'codex', 'instance': 'abcdef01', 'status': 'listening', 'ts': iso(30)}]
        codex = self.agents(entries, [message('note', 'codex', ago=-3600)])['codex']
        self.assertEqual(codex['state'], 'listening', 'A year-ahead entry does not pin "working"')
        self.assertEqual(codex['mode'], 'waiting')

    def test_blocked_wins_over_working_and_idle_is_neutral(self):
        entries = [{'agent': 'codex', 'instance': 'abcdef01', 'status': 'working', 'ts': iso(5)},
                   {'agent': 'codex', 'instance': 'abcdef02', 'status': 'blocked', 'note': 'CI', 'ts': iso(6)}]
        self.assertEqual(self.agents(entries)['codex']['state'], 'blocked')
        idle = self.agents([{'agent': 'claude', 'status': 'idle', 'ts': iso(5)}])['claude']
        self.assertEqual(idle['mode'], 'idle', 'Idle presence is not "waiting for messages"')

    def test_closed_cli_is_not_counted_while_observation_is_unavailable(self):
        from peer_network import local_instances
        counts = local_instances([{'provider': 'claude', 'state': 'sleeping', 'unavailable': True,
                                   'terminal': {'live': False}, 'activity': {}}])
        self.assertEqual(counts, {})


class PresenceExpiryTests(unittest.TestCase):
    def test_presence_expires_from_its_signed_time_without_a_stream_update(self):
        """Presence can expire without a stream change: freshness is recomputed on every read."""
        clean = validate(snapshot(presence=[{'agent': 'codex', 'status': 'working', 'ts': iso(60)}]), NOW)
        self.assertEqual({a['agent']: a['state'] for a in agents_view(clean, NOW)}['codex'], 'working')
        later = NOW + peer_network.PRESENCE_TTL
        self.assertEqual({a['agent']: a['state'] for a in agents_view(clean, later)}['codex'], 'offline',
                         'Same cached snapshot, later clock: the entry has expired')


class ChangeDrivenAuditTests(unittest.TestCase):
    def setUp(self):
        fake = types.ModuleType('context_peer')
        fake.textsafe = types.SimpleNamespace(neutralize=lambda text, multiline=True: text)
        fake.client = types.SimpleNamespace(STREAM='CPEER_MSG')
        self.saved = {name: sys.modules.get(name) for name in ('context_peer', 'context_peer.textsafe', 'context_peer.client')}
        sys.modules.update({'context_peer': fake, 'context_peer.textsafe': fake.textsafe, 'context_peer.client': fake.client})
        import context_peer_bridge
        self.bridge = context_peer_bridge

    def tearDown(self):
        for name, module in self.saved.items():
            sys.modules.pop(name, None) if module is None else sys.modules.__setitem__(name, module)

    def hub(self, threads=100, fail_info=(), decision_failures=0):
        state = {'seq': {'CPEER_MSG': [1, 500, 500], 'KV_CPEER_PRESENCE': [1, 5, 5], 'KV_CPEER_LOG': [1, 2, 2]},
                 'thread_reads': 0, 'decision_failures': decision_failures, 'decision_calls': 0}
        subjects = {f'cpeer.msg.p.t{i}.codex': 1 for i in range(threads)}

        class JetStream:
            async def stream_info(self, name, subjects_filter=None):
                if name in fail_info:
                    raise PermissionError(name)
                first, last, count = state['seq'][name]
                return types.SimpleNamespace(state=types.SimpleNamespace(first_seq=first, last_seq=last, messages=count,
                                                                         subjects=subjects))

        class Peer:
            js = JetStream()

            async def presence_list(self):
                return []

            async def thread(self, project, thread):
                state['thread_reads'] += 1
                return [{'id': thread, 'ts': '2026-12-18T10:00:00Z', '_seq': 1, 'from': 'codex', 'to': 'claude',
                         'project': project, 'thread': thread, 'type': 'note', 'body': 'x', 'refs': []}]

            async def handoff_latest(self, project):
                raise type('NotFoundError', (Exception,), {})()

            async def decision_list(self, project):
                state['decision_calls'] += 1
                if state['decision_failures'] > 0:
                    state['decision_failures'] -= 1
                    raise TimeoutError
                return [{'key': 'k', 'text': 'decidido'}]

            def rejected_summary(self):
                return None

        reader = self.bridge.Reader(Peer(), types.SimpleNamespace(agent='tiamos', role='observer', trusted_keys='/x'))
        return reader, state

    def test_threads_beyond_the_cap_load_while_the_hub_is_idle(self):
        reader, state = self.hub(threads=100)
        sizes = []
        for _ in range(5):
            record = asyncio.run(reader.cycle())
            sizes.append('heartbeat' if record.get('unchanged') else len(record['messages']))
        self.assertEqual(sizes, [40, 80, 100, 'heartbeat', 'heartbeat'])
        state['seq']['KV_CPEER_PRESENCE'][1] += 1
        record = asyncio.run(reader.cycle())
        self.assertEqual((record['threads'], len(record['messages'])), (100, 100), 'A presence change keeps all threads')

    def test_failed_decision_reads_are_retried_without_a_log_change(self):
        reader, state = self.hub(threads=1, decision_failures=1)
        first = asyncio.run(reader.cycle())
        self.assertEqual(first['decisions'], {'p': []})
        second = asyncio.run(reader.cycle())
        self.assertNotIn('unchanged', second, 'A failed read keeps the cycle active')
        self.assertEqual(second['decisions']['p'][0]['text'], 'decidido')
        self.assertTrue(asyncio.run(reader.cycle()).get('unchanged'))

    def test_middle_deletions_and_unavailable_sources(self):
        reader, state = self.hub(threads=1, fail_info=('KV_CPEER_LOG',))
        asyncio.run(reader.cycle())
        self.assertTrue(asyncio.run(reader.cycle()).get('unchanged'), 'A missing source is not a change every cycle')
        state['seq']['CPEER_MSG'][2] -= 1  # same first/last sequence, one message deleted in the middle
        self.assertNotIn('unchanged', asyncio.run(reader.cycle()))


HEARTBEAT_BRIDGE = '''
import json, time
print(json.dumps({"v": 1, "status": "ok", "identity": "tiamos", "role": "observer", "agents": ["claude"],
                  "presence": [], "messages": [], "handoffs": {}, "decisions": {}, "threads": 0}), flush=True)
time.sleep(0.4)
print(json.dumps({"v": 1, "status": "ok", "unchanged": True, "ts": 1}), flush=True)
time.sleep(30)
'''


class HeartbeatReaderTests(unittest.TestCase):
    def test_heartbeat_line_refreshes_age_and_keeps_the_snapshot(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = Path(folder.name) / 'config.toml'
        config.write_text('role = "observer"\n')
        bridge = Path(folder.name) / 'bridge.py'
        bridge.write_text(HEARTBEAT_BRIDGE)
        network = PeerNetwork(config=config, python=sys.executable, bridge=bridge)
        self.addCleanup(network.close)
        network.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not network.snapshot:
            time.sleep(.02)
        first, first_ok, version = network.snapshot, network.last_ok, network.version
        while time.monotonic() < deadline and network.last_ok == first_ok:
            time.sleep(.02)
        self.assertIs(network.snapshot, first, 'A heartbeat never replaces the snapshot')
        self.assertGreater(network.last_ok, first_ok)
        self.assertEqual(network.version, version, 'Nothing new to redraw')


class FactoryTests(unittest.TestCase):
    def decision(self, slug, text, stamp='20261218T150000000Z', author='claude'):
        return {'key': f'coord.decision.{stamp}.{slug}.{author}', 'author': author, 'text': text,
                'ts': '2026-12-18T15:00:00Z'}

    def test_stages_wip_and_administrator_from_explicit_patterns(self):
        from peer_network import factory_view
        plan = ('Factory master plan v2 (administrator: claude).\n- Stages\n  - Stage 1, now: Codex 2 tasks.\n'
                '  - Stage 2: second worker.\n  - Stage 3: second builder.')
        decisions = {'coord': [self.decision('factory-master-plan', plan),
                               self.decision('factory-wip', 'Limits, stage 1, old.', '20261218T140000000Z'),
                               self.decision('factory-wip', 'Limits (administrator: claude), stage 2, now.', '20261218T160000000Z'),
                               self.decision('factory-leaderless', 'No single point of failure.')]}
        view = factory_view(validate(snapshot(decisions=decisions, messages=[message('note', 'claude', ago=60)]), NOW), NOW)
        self.assertEqual([s['number'] for s in view['stages']], [1, 2, 3])
        self.assertEqual(view['current_stage'], 2, 'The newest WIP decision states the active stage')
        self.assertEqual(view['wip']['text'], 'Limits (administrator: claude), stage 2, now.')
        self.assertEqual((view['administrator'], view['administrator_present']), ('claude', True))
        self.assertTrue(view['leaderless'])

    def test_missing_administrator_is_shown_absent_not_required(self):
        from peer_network import factory_view
        decisions = {'coord': [self.decision('factory-wip', 'Limits (administrator: codex), stage 1.')]}
        view = factory_view(validate(snapshot(decisions=decisions), NOW), NOW)
        self.assertEqual((view['administrator'], view['administrator_present']), ('codex', False))
        self.assertEqual(view['stages'], [])

    def test_tasks_per_agent_close_on_release_and_review_result(self):
        from peer_network import agent_tasks
        items = [message('claim', 'codex', thread='ai-sdlc-1', ago=600),
                 message('release', 'codex', thread='ai-sdlc-1', ago=300),
                 message('claim', 'codex', thread='ai-sdlc-2', ago=200),
                 message('blocked', 'codex', 'human', thread='ai-sdlc-3', ago=100),
                 message('blocked', 'codex', thread='ai-sdlc-4', ago=90, body='Waiting on CI'),
                 message('review-result', 'claude', 'codex', thread='ai-sdlc-2', ago=50),
                 message('claim', 'claude', thread='ai-sdlc-9', ago=3 * 86400)]
        tasks = agent_tasks(validate(snapshot(messages=items), NOW)['messages'], NOW)
        codex = [(t['thread'], t['type'], t['needs_approval']) for t in tasks['codex']]
        self.assertEqual(codex, [('ai-sdlc-3', 'blocked', True), ('ai-sdlc-4', 'blocked', False),
                                 ('ai-sdlc-2', 'claim', False)], 'Approval first, then blocked, then newest')
        self.assertTrue(tasks['claude'][0]['stale'], 'Older than 24 h is not active')
        self.assertNotIn('ai-sdlc-1', [t['thread'] for t in tasks['codex']])


class FactoryAuditTests(unittest.TestCase):
    def decision(self, slug, text, stamp='20261218T150000000Z', ts=None, author='claude'):
        return {'key': f'coord.decision.{stamp}.{slug}.{author}', 'author': author, 'text': text,
                'ts': ts or iso(600)}

    def test_newest_follows_stream_order_and_ignores_future_dates(self):
        from peer_network import factory_view
        items = [self.decision('factory-wip', 'Limits, stage 3.', '20991231T000000000Z', ts=iso(-86400 * 365)),
                 self.decision('factory-wip', 'Limits (administrator: codex), stage 1.', '20261218T100000000Z'),
                 self.decision('factory-wip', 'Limits, stage 2.', '20260101T000000000Z')]  # newest in stream order
        view = factory_view(validate(snapshot(decisions={'coord': items}), NOW), NOW)
        self.assertEqual(view['current_stage'], 2, 'The last entry in stream order wins, not the key text')
        future_only = factory_view(validate(snapshot(decisions={'coord': items[:1]}), NOW), NOW)
        self.assertIsNone(future_only['wip'], 'A future-dated decision is ignored')

    def test_bridge_keeps_the_newest_per_slug_so_a_plan_stays(self):
        fake = types.ModuleType('context_peer')
        fake.textsafe = types.SimpleNamespace(neutralize=lambda text, multiline=True: text)
        fake.client = types.SimpleNamespace(STREAM='CPEER_MSG')
        saved = {name: sys.modules.get(name) for name in ('context_peer', 'context_peer.textsafe', 'context_peer.client')}
        sys.modules.update({'context_peer': fake, 'context_peer.textsafe': fake.textsafe, 'context_peer.client': fake.client})
        try:
            import context_peer_bridge
            items = [self.decision('factory-master-plan', '- Stage 1, now: a')] + \
                [self.decision('factory-wip', f'stage {i}', f'20261218T15{i:02d}00000Z') for i in range(25)]
            kept = context_peer_bridge.newest_per_slug(items)
            self.assertEqual([k['key'].split('.')[-2] for k in kept], ['factory-master-plan', 'factory-wip'])
            self.assertEqual(kept[-1]['text'], 'stage 24')
            big = {'p': [{'key': 'k', 'text': 'x' * 150_000}, {'key': 'k2', 'text': 'y' * 150_000}]}
            context_peer_bridge.budget_decisions(big)
            self.assertLessEqual(sum(len(i['text']) for i in big['p']), context_peer_bridge.MAX_DECISION_TOTAL + 1)
        finally:
            for name, module in saved.items():
                sys.modules.pop(name, None) if module is None else sys.modules.__setitem__(name, module)

    def test_review_result_answers_the_authors_request_and_old_approvals_stay(self):
        from peer_network import agent_tasks
        items = [message('review-request', 'codex', 'claude', thread='ai-sdlc-5', ago=500),
                 message('review-result', 'claude', 'codex', thread='ai-sdlc-5', ago=100),
                 message('blocked', 'codex', 'human', thread='ai-sdlc-6', ago=3 * 86400)]
        tasks = agent_tasks(validate(snapshot(messages=items), NOW)['messages'], NOW)['codex']
        self.assertEqual([t['thread'] for t in tasks], ['ai-sdlc-6'], 'The reviewed request is closed')
        self.assertFalse(tasks[0]['stale'], 'A blocker waiting on the human stays active after 24 h')

    def test_administrator_patterns_skip_none_and_former(self):
        from peer_network import factory_view
        for text_value in ('Limits (administrator: none), stage 1.', 'Note: former administrator: codex. stage 1'):
            view = factory_view(validate(snapshot(decisions={'coord': [self.decision('factory-wip', text_value)]}), NOW), NOW)
            self.assertIsNone(view['administrator'], text_value)


OVERSIZED_BRIDGE = '''
import json, sys, time
print(json.dumps({"v": 1, "status": "ok", "identity": "tiamos", "role": "observer", "agents": [], "presence": [],
                  "messages": [], "handoffs": {}, "decisions": {}, "threads": 0}), flush=True)
sys.stdout.write(json.dumps({"v": 1, "status": "ok", "decisions": {"p": [{"key": "k", "text": "x" * 5000000}]}}) + "\\n")
sys.stdout.flush()
print(json.dumps({"v": 1, "status": "ok", "unchanged": True, "ts": 1}), flush=True)
time.sleep(30)
'''


class OversizedSnapshotTests(unittest.TestCase):
    def test_an_oversized_snapshot_is_reported_and_heartbeats_do_not_hide_it(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = Path(folder.name) / 'config.toml'
        config.write_text('role = "observer"\n')
        bridge = Path(folder.name) / 'bridge.py'
        bridge.write_text(OVERSIZED_BRIDGE)
        network = PeerNetwork(config=config, python=sys.executable, bridge=bridge)
        self.addCleanup(network.close)
        network.start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not network.oversized:
            time.sleep(.05)
        time.sleep(.5)  # let the following heartbeat arrive
        self.assertTrue(network.oversized)
        self.assertEqual(network.status()['state'], 'stale', 'A frozen snapshot is never shown as fresh')


class ExtendedPresenceTests(unittest.TestCase):
    """context-peer #30: resting/account/working fields; old and new records coexist during rollout."""

    def agent(self, presence=(), messages=()):
        from peer_network import agents_view
        view = agents_view(validate(snapshot(presence=list(presence), messages=list(messages)), NOW), NOW)
        return {a['agent']: a for a in view}

    def test_resting_with_deadline_reason_and_account(self):
        codex = self.agent([{'agent': 'codex', 'status': 'resting', 'note': '', 'project': 'ai-sdlc', 'ts': iso(30),
                             'until': iso(-1800), 'reason': 'usage-limit', 'account': 'openai-dev'}])['codex']
        self.assertEqual(codex['state'], 'resting')
        self.assertEqual(codex['mode'], 'resting')
        self.assertEqual(codex['rest_until'], NOW + 1800)
        self.assertEqual((codex['rest_reason'], codex['account']), ('usage-limit', 'openai-dev'))

    def test_working_carries_the_task_thread_and_start(self):
        claude = self.agent([{'agent': 'claude', 'status': 'working', 'note': 'x', 'project': 'p', 'ts': iso(10),
                              'started': iso(600), 'thread': 'ai-sdlc-42'}])['claude']
        self.assertEqual((claude['task_thread'], claude['task_started']), ('ai-sdlc-42', NOW - 600))

    def test_old_records_still_work_and_bad_fields_are_dropped(self):
        view = self.agent([
            {'agent': 'claude', 'status': 'idle', 'note': '', 'project': 'p', 'ts': iso(10)},  # pre-#30 record
            {'agent': 'codex', 'status': 'resting', 'note': '', 'project': 'p', 'ts': iso(10),
             'until': '2026-12-18 17:00', 'reason': 'boredom', 'account': 'sergio@example.com'}])
        self.assertEqual(view['claude']['state'], 'idle')
        self.assertEqual(view['claude']['account'], '')
        codex = view['codex']
        self.assertEqual(codex['state'], 'resting')
        self.assertIsNone(codex['rest_until'], 'Only strict UTC ISO 8601 times')
        self.assertEqual((codex['rest_reason'], codex['account']), ('', ''), 'No free text, no logins')

    def test_strict_utc_times(self):
        from peer_network import utc_time
        self.assertIsNotNone(utc_time('2026-12-18T17:00:00Z'))
        self.assertIsNotNone(utc_time('2026-12-18T17:00:00.500000Z'))
        for value in ('2026-12-18T17:00:00+00:00', '2026-12-18T17:00:00', '2026-12-18', 1797000000, None,
                      '2026-12-18T17:00:00.5Z', '2026-12-18T17:00:00.000000Z', '2026-12-18T17:00:00Z\n'):
            self.assertIsNone(utc_time(value), value)

    REPORT_BODY = '0f8a5c2e-1b2c-4d3e-8f90-a1b2c3d4e5f6: child-exit-unconfirmed pid=4242'

    def report(self, ago=600, seq=None):
        return message('blocked', 'codex', to='claude', thread='coord-x', project='coord', ago=ago,
                       body=self.REPORT_BODY, **({'seq': seq} if seq is not None else {}))

    def test_unconfirmed_child_exit_is_sticky_until_cleared(self):
        report = self.report()
        fresh_idle = {'agent': 'codex', 'status': 'idle', 'note': '', 'project': 'coord', 'ts': iso(5)}
        codex = self.agent([fresh_idle], [report])['codex']
        self.assertEqual(codex['state'], 'blocked', 'A later presence does not hide it')
        self.assertEqual(codex['unsafe']['pid'], 4242)
        self.assertEqual(codex['mode_source'], 'proceso hijo sin confirmar')
        not_clearing = [message('release', 'codex', thread='coord-y', project='coord', ago=300),
                        message('answer', 'human', to='claude', thread='coord-x', project='coord', ago=60),
                        message('release', 'antigravity', thread='coord-x', project='coord', ago=60)]
        for other in not_clearing:
            self.assertEqual(self.agent([fresh_idle], [report, other])['codex']['state'], 'blocked', other)
        for clear in (message('release', 'codex', thread='coord-x', project='coord', ago=60),
                      message('ack', 'codex', thread='coord-x', project='coord', ago=60),
                      message('answer', 'human', to='codex', thread='coord-x', project='coord', ago=60),
                      message('answer', 'human', to='*', thread='coord-x', project='coord', ago=60,
                              reply_to=report['id'])):
            cleared = self.agent([fresh_idle], [report, clear])['codex']
            self.assertEqual(cleared['state'], 'idle', clear)
            self.assertIsNone(cleared['unsafe'])

    def test_only_the_exact_upstream_body_counts(self):
        for body in ('fixed earlier child-exit-unconfirmed pid=99, all good',
                     'task x for y: dead-lettered: child-exit-unconfirmed pid=7',
                     self.REPORT_BODY + ' extra'):
            blocked = message('blocked', 'codex', thread='coord-x', project='coord', body=body)
            self.assertIsNone(self.agent([], [blocked])['codex']['unsafe'], body)

    def test_hub_order_decides_not_the_sender_clock(self):
        report = self.report(ago=100, seq=500)
        # The human's clock runs behind: its answer claims an earlier time but came later in the hub.
        late = message('answer', 'human', to='codex', thread='coord-x', project='coord', ago=150, seq=501)
        self.assertIsNone(self.agent([], [report, late])['codex']['unsafe'])
        early = message('answer', 'human', to='codex', thread='coord-x', project='coord', ago=50, seq=499)
        self.assertIsNotNone(self.agent([], [report, early])['codex']['unsafe'])

    def test_an_open_report_survives_the_message_window_until_cleared(self):
        from peer_network import open_unsafe, agents_view
        carried = open_unsafe(validate(snapshot(messages=[self.report(seq=10)]), NOW)['messages'])
        later = validate(snapshot(messages=[message('note', 'claude', ago=5, seq=900)]), NOW)
        later['unsafe_open'] = open_unsafe(later['messages'], carried)
        codex = {a['agent']: a for a in agents_view(later, NOW)}['codex']
        self.assertEqual(codex['state'], 'blocked', 'The report left the window but was never cleared')
        clear = validate(snapshot(messages=[message('ack', 'codex', thread='coord-x', project='coord', seq=901)]), NOW)
        self.assertEqual(open_unsafe(clear['messages'], later['unsafe_open']), [])

    def test_a_resting_administrator_is_shown_as_resting(self):
        from peer_network import factory_view
        decision = {'key': 'coord.decision.20261218T150000000Z.factory-wip.claude', 'author': 'claude',
                    'text': 'Limits (administrator: claude), stage 1.', 'ts': iso(600)}
        raw = snapshot(decisions={'coord': [decision]},
                       presence=[{'agent': 'claude', 'status': 'resting', 'note': '', 'project': 'coord', 'ts': iso(5),
                                  'until': iso(-600), 'reason': 'manual'}])
        view = factory_view(validate(raw, NOW), NOW)
        self.assertFalse(view['administrator_present'])
        self.assertEqual(view['administrator_state'], 'resting')

    def test_bridge_passes_the_new_fields_through(self):
        fake = types.ModuleType('context_peer')
        fake.textsafe = types.SimpleNamespace(neutralize=lambda text, multiline=True: text)
        saved = {name: sys.modules.get(name) for name in ('context_peer', 'context_peer.textsafe')}
        sys.modules.update({'context_peer': fake, 'context_peer.textsafe': fake.textsafe})
        try:
            import context_peer_bridge
            record = context_peer_bridge.presence_record(
                {'agent': 'codex', 'status': 'resting', 'note': '', 'project': 'p', 'ts': 'x',
                 'until': '2026-12-18T17:00:00Z', 'reason': 'usage-limit', 'account': 'openai', 'started': None})
            self.assertEqual((record['until'], record['reason'], record['account']),
                             ('2026-12-18T17:00:00Z', 'usage-limit', 'openai'))
            self.assertNotIn('started', record, 'Only strings pass')
        finally:
            for name, module in saved.items():
                sys.modules.pop(name, None) if module is None else sys.modules.__setitem__(name, module)


class WindowsWslTests(unittest.TestCase):
    """tiamos on Windows reads the hub through WSL2, where context-peer and its credentials live."""

    def marker(self, content):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / 'wsl.json'
        if content is not None:
            path.write_text(content, encoding='utf-8')
        return path

    def test_marker_names_the_distribution(self):
        from peer_network import wsl_distro
        self.assertEqual(wsl_distro(self.marker('{"version": 1, "distro": "Ubuntu-24.04"}')), 'Ubuntu-24.04')
        self.assertEqual(wsl_distro(self.marker('{"version": 1, "distro": ""}')), '', 'Default distribution')
        self.assertEqual(wsl_distro(self.marker('\ufeff{"version": 1, "distro": "Debian"}')), 'Debian',
                         'A marker re-saved with a BOM still works')
        for bad in (None, 'not json', '[]', '{"version": 2, "distro": "x"}', '{"version": true, "distro": "x"}',
                    '{"version": 1, "distro": "-d evil"}', '{"version": 1, "distro": "a b"}',
                    '{"version": 1, "distro": "x;rm"}', '{"version": 1, "distro": 7}',
                    '{"version": 1, "distro": false}', '{"version": 1, "distro": []}',
                    '{"version": 1, "distro": "x", "pad": "' + 'a' * 5000 + '"}'):
            self.assertIsNone(wsl_distro(self.marker(bad)), bad[:60] if bad else bad)

    def test_command_and_environment(self):
        from unittest.mock import patch
        from peer_network import WSL_SCRIPT
        from peer_network import wsl_executable
        network = PeerNetwork(wsl='Ubuntu')
        with patch.dict(os.environ, {'SYSTEMROOT': 'C:\\Windows'}):
            exe = wsl_executable()
            self.assertEqual(network.command(), [exe, '-d', 'Ubuntu', '--cd', '~', '--exec', 'sh', '-c', WSL_SCRIPT])
            self.assertEqual(PeerNetwork(wsl='').command()[1:3], ['--cd', '~'])
        self.assertTrue(exe.endswith(os.path.join('System32', 'wsl.exe')), 'Absolute, never searched on PATH')
        self.assertIn('TIAMOS_PARENT_PIPE=1', WSL_SCRIPT)
        with patch.dict(os.environ, {'SYSTEMROOT': 'C:\\Windows', 'WSLENV': 'SECRET/u', 'GITHUB_TOKEN': 't',
                                     'CPEER_CONFIG': 'x'}, clear=False):
            env = network.environment()
        self.assertEqual(env.get('SYSTEMROOT'), 'C:\\Windows')
        self.assertEqual(env['PATH'], os.path.join('C:\\Windows', 'System32'), 'Windows PATH is not forwarded')
        for leaked in ('WSLENV', 'GITHUB_TOKEN', 'CPEER_CONFIG', 'CPEER_STATE_DIR'):
            self.assertNotIn(leaked, env)
        with patch('peer_network.os.path.isfile', return_value=False):
            self.assertFalse(network.configured(), 'No WSL: disabled, never an error loop')
        with patch('peer_network.os.path.isfile', return_value=True):
            self.assertTrue(network.configured())

    def test_the_marker_applies_only_on_windows_with_default_paths(self):
        from unittest.mock import patch
        marker = self.marker('{"version": 1, "distro": "Ubuntu"}')
        with patch('peer_network.WSL_MARKER', marker), patch('peer_network.os.name', 'nt'):
            self.assertEqual(PeerNetwork().wsl, 'Ubuntu')
            self.assertIsNone(PeerNetwork(config=marker, python=marker, bridge=marker).wsl,
                              'Explicit local paths (tests, overrides) never switch to WSL')
        with patch('peer_network.WSL_MARKER', marker):
            self.assertIsNone(PeerNetwork().wsl if os.name != 'nt' else None)

    def test_a_helper_that_exits_without_data_is_an_error(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        config = Path(folder.name) / 'config.toml'
        config.write_text('role = "observer"\n')
        bridge = Path(folder.name) / 'bridge.py'
        bridge.write_text('import sys; sys.exit(127)\n')
        network = PeerNetwork(config=config, python=sys.executable, bridge=bridge, backoff=30)
        self.addCleanup(network.close)
        network.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not network.error:
            time.sleep(.05)
        self.assertIn('127', network.error or '', 'Not an endless "connecting"')

    def test_the_reader_exits_when_its_parent_closes_stdin(self):
        import subprocess
        code = ('import sys, time; sys.path.insert(0, sys.argv[1]); import context_peer_bridge as b; '
                'b.watch_parent_pipe(); print("ready", flush=True); time.sleep(30)')
        child = subprocess.Popen([sys.executable, '-c', code, str(Path(__file__).parent)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        self.addCleanup(child.stdout.close)
        self.assertEqual(child.stdout.readline().strip(), b'ready')
        child.stdin.close()
        self.assertEqual(child.wait(timeout=10), 0)

    def test_reader_defaults_to_tiamos_own_configuration(self):
        fake = types.ModuleType('context_peer')
        fake.textsafe = types.SimpleNamespace(neutralize=lambda text, multiline=True: text)
        saved = {name: sys.modules.get(name) for name in ('context_peer', 'context_peer.textsafe')}
        sys.modules.update({'context_peer': fake, 'context_peer.textsafe': fake.textsafe})
        try:
            import context_peer_bridge
            from unittest.mock import patch
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop('CPEER_CONFIG', None)
                os.environ.pop('CPEER_STATE_DIR', None)
                context_peer_bridge.default_environment()
                self.assertTrue(os.environ['CPEER_CONFIG'].endswith(os.path.join('tiamos', 'context-peer', 'config.toml'))
                                or os.environ['CPEER_CONFIG'].endswith('tiamos/context-peer/config.toml'))
            with patch.dict(os.environ, {'CPEER_CONFIG': '/given/config.toml'}, clear=False):
                context_peer_bridge.default_environment()
                self.assertEqual(os.environ['CPEER_CONFIG'], '/given/config.toml', 'An explicit value wins')
        finally:
            for name, module in saved.items():
                sys.modules.pop(name, None) if module is None else sys.modules.__setitem__(name, module)

    def test_installer_writes_a_secret_free_marker_inside_wsl(self):
        import importlib.util
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('install_context_peer', Path(__file__).parent / 'scripts' / 'install_context_peer.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with patch.object(installer, 'windows_home', return_value=Path(folder.name)), \
             patch.dict(os.environ, {'WSL_DISTRO_NAME': 'Ubuntu-24.04'}):
            marker = installer.write_windows_marker()
        self.assertEqual(json.loads(marker.read_text()), {'version': 1, 'distro': 'Ubuntu-24.04'})
        from peer_network import wsl_distro
        self.assertEqual(wsl_distro(marker), 'Ubuntu-24.04', 'What the installer writes, tiamos accepts')
        with patch.object(installer, 'windows_home', return_value=None):
            self.assertIsNone(installer.write_windows_marker(), 'Native Linux: no marker')
        import io
        from contextlib import redirect_stdout
        with patch.object(installer, 'write_windows_marker', side_effect=PermissionError), \
             patch.object(installer, 'in_wsl', return_value=True), \
             patch.dict(os.environ, {'WSL_DISTRO_NAME': 'Ubuntu'}):
            out = io.StringIO()
            with redirect_stdout(out):
                installer.announce_windows()  # never raises: the install already succeeded
        self.assertIn('wsl.json', out.getvalue())
        self.assertIn('"distro": "Ubuntu"', out.getvalue())

    def test_windows_profile_names_with_accents(self):
        import importlib.util
        import subprocess
        from unittest.mock import patch
        spec = importlib.util.spec_from_file_location('install_context_peer', Path(__file__).parent / 'scripts' / 'install_context_peer.py')
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name) / 'Sebastián'
        home.mkdir()

        def fake_run(argv, **kwargs):
            if argv[0] == 'powershell.exe':
                return subprocess.CompletedProcess(argv, 0, stdout='C:\\Users\\Sebastián'.encode('utf-8'))
            if argv[-1] == 'C:\\':
                return subprocess.CompletedProcess(argv, 0, stdout=folder.name)
            return subprocess.CompletedProcess(argv, 0, stdout=str(home))
        with patch.object(installer, 'in_wsl', return_value=True), patch.object(installer.subprocess, 'run', fake_run):
            self.assertEqual(installer.windows_home(), home)

        def cp850(argv, **kwargs):  # cmd-style OEM output must not crash the installer
            if argv[0] == 'powershell.exe':
                return subprocess.CompletedProcess(argv, 0, stdout='C:\\Users\\Sebastián'.encode('cp850'))
            return subprocess.CompletedProcess(argv, 0, stdout=folder.name)
        with patch.object(installer, 'in_wsl', return_value=True), patch.object(installer.subprocess, 'run', cp850):
            self.assertIsNone(installer.windows_home())
