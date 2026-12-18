"""Read-only context-peer reader, run by tiamos in its own virtual environment.

tiamos itself never imports context_peer: this process does, with an observer
identity that cannot publish. It reads verified items only (presence, message
threads, the latest handoff and decisions; the library drops anything with a
missing, invalid or unknown signature) and prints one JSON snapshot per line
on stdout. Peer text is neutralised by the library before it leaves.
Credentials are referenced by path in the config and never printed.

Usage (tiamos starts it): python -I context_peer_bridge.py
Environment: CPEER_CONFIG, CPEER_STATE_DIR, TIAMOS_CPEER_INTERVAL (seconds).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import tomllib
from pathlib import Path

MAX_MESSAGES = 400
MAX_BODY = 600
MAX_REFS = 8
MAX_REF = 300
MAX_THREADS = 200


def emit(record):
    sys.stdout.write(json.dumps(record, ensure_ascii=False) + '\n')
    sys.stdout.flush()


def trusted_identities(path):
    """Identity names from trusted_keys.toml (public keys file); never the keys."""
    try:
        with open(path, 'rb') as stream:
            data = tomllib.load(stream)
    except (OSError, tomllib.TOMLDecodeError, TypeError):
        return []
    table = data.get('keys', data) if isinstance(data, dict) else {}
    return sorted(name for name in table if isinstance(name, str))[:64]


def clean(text, limit, multiline=True):
    from context_peer import textsafe
    text = textsafe.neutralize(str(text or ''), multiline=multiline)
    return text if len(text) <= limit else text[:limit - 1] + '…'


def message_record(env):
    refs = [clean(ref, MAX_REF, False) for ref in (env.get('refs') or [])[:MAX_REFS] if isinstance(ref, str)]
    record = {'id': clean(env.get('id'), 80, False), 'ts': clean(env.get('ts'), 40, False),
              'seq': int(env.get('_seq') or 0), 'from': clean(env.get('from'), 64, False),
              'to': clean(env.get('to'), 64, False), 'project': clean(env.get('project'), 64, False),
              'thread': clean(env.get('thread'), 120, False), 'type': clean(env.get('type'), 32, False),
              'body': clean(env.get('body'), MAX_BODY), 'refs': refs,
              'reply_to': clean(env.get('reply_to'), 80, False) if env.get('reply_to') else None}
    if env.get('verdict'):
        record['verdict'] = clean(env.get('verdict'), 32, False)
    return record


def presence_record(entry):
    return {'agent': clean(entry.get('agent'), 64, False), 'status': clean(entry.get('status'), 32, False),
            'project': clean(entry.get('project'), 64, False), 'note': clean(entry.get('note'), 200, False),
            'ts': clean(entry.get('ts'), 40, False)}


class Reader:
    def __init__(self, peer, cfg):
        self.peer, self.cfg = peer, cfg
        self.counts = {}
        self.threads = {}

    async def thread_counts(self):
        from context_peer.client import STREAM
        info = await self.peer.js.stream_info(STREAM, subjects_filter='cpeer.msg.>')
        counts = {}
        for subject, count in (info.state.subjects or {}).items():
            parts = subject.split('.')
            # Both subject formats (5 and 6 tokens) start cpeer.msg.<project>.<thread>.
            if len(parts) >= 5:
                counts[(parts[2], parts[3])] = counts.get((parts[2], parts[3]), 0) + count
        return dict(sorted(counts.items(), key=lambda item: -item[1])[:MAX_THREADS])

    async def snapshot(self):
        peer = self.peer
        presence = [presence_record(entry) for entry in await peer.presence_list()]
        counts = await self.thread_counts()
        for key, count in counts.items():
            # Re-read only threads that changed; thread() verifies every message.
            if self.counts.get(key) != count:
                self.threads[key] = [message_record(env) for env in await peer.thread(*key)]
        self.threads = {key: value for key, value in self.threads.items() if key in counts}
        self.counts = counts
        messages = sorted((m for thread in self.threads.values() for m in thread),
                          key=lambda m: (m['ts'], m['seq']))[-MAX_MESSAGES:]
        projects = sorted({project for project, _ in counts} | {p['project'] for p in presence if p['project']})
        handoffs, decisions = {}, {}
        for project in projects[:32]:
            try:
                key, _text = await peer.handoff_latest(project)
                handoffs[project] = {'key': clean(key, 200, False)}
            except Exception:  # noqa: BLE001 - no handoff yet, or one we cannot verify
                pass
            try:
                decisions[project] = [{k: clean(v, 400 if k == 'text' else 120, k == 'text')
                                       for k, v in item.items() if isinstance(v, str)}
                                      for item in (await peer.decision_list(project))[-20:]]
            except Exception:  # noqa: BLE001
                decisions[project] = []
        return {'v': 1, 'status': 'ok', 'ts': time.time(), 'identity': self.cfg.agent, 'role': self.cfg.role,
                'agents': trusted_identities(self.cfg.trusted_keys), 'presence': presence,
                'messages': messages, 'handoffs': handoffs, 'decisions': decisions,
                'threads': len(counts), 'rejected': peer.rejected_summary()}


async def run():
    from context_peer import config as config_module
    from context_peer.client import Peer
    interval = max(5.0, float(os.environ.get('TIAMOS_CPEER_INTERVAL') or 20))
    parent = os.getppid()
    backoff = 5.0
    while os.getppid() == parent:  # the parent (tiamos) exited: stop
        try:
            cfg = config_module.load(Path(os.environ['CPEER_CONFIG']))
            if cfg.role != 'observer':
                emit({'v': 1, 'status': 'error', 'ts': time.time(),
                      'error': 'tiamos only connects with an observer (read-only) identity.'})
                return
            async with Peer(cfg) as peer:
                reader = Reader(peer, cfg)
                backoff = 5.0
                while os.getppid() == parent:
                    emit(await reader.snapshot())
                    await asyncio.sleep(interval)
        except Exception as error:  # noqa: BLE001 - report the class, never secrets
            emit({'v': 1, 'status': 'error', 'ts': time.time(), 'error': type(error).__name__,
                  'retry_in': backoff})
            await asyncio.sleep(backoff)
            backoff = min(120.0, backoff * 2)


if __name__ == '__main__':
    try:
        asyncio.run(run())
    except (KeyboardInterrupt, BrokenPipeError):
        pass
