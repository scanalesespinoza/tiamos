"""Read-only context-peer reader, run by tiamos in its own virtual environment.

tiamos itself never imports context_peer: this process does, with an observer
identity that cannot publish. It reads verified items only (presence, message
threads, the latest handoff and decisions; the library drops anything with a
missing, invalid or unknown signature) and prints one JSON snapshot per line
on stdout. Peer text is neutralised by the library before it leaves.
Credentials are referenced by path in the config and never printed.

Usage (tiamos starts it): python -I context_peer_bridge.py
Environment: CPEER_CONFIG, CPEER_STATE_DIR (default: tiamos's own configuration under
~/.config/tiamos/context-peer, which is how tiamos on Windows runs it inside WSL2).

Change-driven polling: each cycle reads only STREAM.INFO of the message,
presence and log streams (3 requests) and re-reads a source only when its
sequence moved. A cycle without changes emits a small heartbeat instead of
the snapshot. Intervals: 10 s after a change, then 30, 60 and up to 120 s
while idle, with jitter. One long-lived connection; nothing is written to
disk per cycle.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import re
import sys
import time
import tomllib
from pathlib import Path

MAX_MESSAGES = 400
MAX_BODY = 600
MAX_REFS = 8
MAX_REF = 300
MAX_THREADS = 200
MAX_REREADS = 40
MAX_DECISION = 8000  # plans and guidance are a few KB; read only when the log moves
MAX_DECISION_TOTAL = 200_000  # characters of decision text per snapshot, across projects
SOURCES = ('CPEER_MSG', 'KV_CPEER_PRESENCE', 'KV_CPEER_LOG')
ACTIVE_INTERVAL = 10.0
IDLE_INTERVALS = (30.0, 60.0, 120.0)
# context-peer's own token rule (envelope.check_token). Raw stream subjects are
# untrusted: any hub user can store bytes on any subject, so a subject token
# that the library would refuse is skipped instead of failing the snapshot.
TOKEN = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$')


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


def newest_per_slug(items, limit=32):
    """The newest decision per slug, in stream order (the library lists oldest first).

    A plan written once must not fall out of view behind newer decisions of another slug.
    Ordering follows the list (stream sequence), never the writer-chosen key timestamp.
    """
    newest = {}
    for item in items:
        key = item.get('key') if isinstance(item, dict) else None
        if not isinstance(key, str):
            continue
        parts = key.split('.')
        slug = parts[-2] if len(parts) >= 5 else key
        newest.pop(slug, None)  # re-insert so dict order stays stream order
        newest[slug] = {k: clean(v, MAX_DECISION if k == 'text' else 120, k == 'text')
                        for k, v in item.items() if isinstance(v, str)}
    return list(newest.values())[-limit:]


def budget_decisions(decisions):
    """Keep the snapshot bounded: truncate decision text beyond a total character budget."""
    used = 0
    for items in decisions.values():
        for item in items:
            room = max(0, MAX_DECISION_TOTAL - used)
            if len(item.get('text', '')) > room:
                item['text'] = item['text'][:room] + ('…' if room else '')
            used += len(item.get('text', ''))


def presence_record(entry):
    record = {'agent': clean(entry.get('agent'), 64, False), 'status': clean(entry.get('status'), 32, False),
              'project': clean(entry.get('project'), 64, False), 'note': clean(entry.get('note'), 200, False),
              'ts': clean(entry.get('ts'), 40, False)}
    # Per-instance presence (context-peer #22) and rest/task presence (#30) add these;
    # passed through when present, validated again by tiamos.
    for key in ('host', 'instance', 'account', 'until', 'reason', 'started', 'thread'):
        if isinstance(entry.get(key), str):
            record[key] = clean(entry[key], 120 if key == 'thread' else 64, False)
    return record


class Reader:
    def __init__(self, peer, cfg):
        self.peer, self.cfg = peer, cfg
        self.counts = {}
        self.threads = {}
        self.verified = set()  # threads that produced at least one verified message
        self.sequences = {}
        self.totals = {}           # message count per thread from the last thread_counts()
        self.pending = False       # threads or log entries still to read: keep cycling actively
        self.log_failed = set()    # projects whose handoff/decision read failed: retried next cycle
        self.presence = []
        self.handoffs, self.decisions = {}, {}
        self.snapshot_cache = None

    async def thread_counts(self):
        from context_peer.client import STREAM
        info = await self.peer.js.stream_info(STREAM, subjects_filter='cpeer.msg.>')
        counts = {}
        for subject, count in (info.state.subjects or {}).items():
            parts = subject.split('.')
            # Both subject formats (5 and 6 tokens) start cpeer.msg.<project>.<thread>.
            if len(parts) >= 5 and TOKEN.match(parts[2]) and TOKEN.match(parts[3]):
                counts[(parts[2], parts[3])] = counts.get((parts[2], parts[3]), 0) + count
        # Threads with verified messages come first, so junk subjects cannot push them out.
        ranked = sorted(counts.items(), key=lambda item: (item[0] not in self.verified, -item[1]))
        return dict(ranked[:MAX_THREADS])

    async def stream_sequences(self):
        """First and last sequence per source: the cheapest change detector (3 requests)."""
        result = {}
        for name in SOURCES:
            try:
                state = (await self.peer.js.stream_info(name)).state
                # The message count also catches deletions from the middle of a stream.
                result[name] = (int(state.first_seq or 0), int(state.last_seq or 0),
                                int(getattr(state, 'messages', 0) or 0))
            except Exception:  # noqa: BLE001 - a stable sentinel: a missing source is not a change each cycle
                result[name] = 'unavailable'
        return result

    async def cycle(self):
        """A full snapshot when any source moved, otherwise a heartbeat."""
        sequences = await self.stream_sequences()
        changed = {name for name in SOURCES if sequences.get(name) != self.sequences.get(name)}
        if self.pending:
            # Work left by the per-cycle cap or a failed read continues without a hub change.
            changed |= {'CPEER_MSG', 'KV_CPEER_LOG'}
        if self.snapshot_cache is not None and not changed:
            return {'v': 1, 'status': 'ok', 'unchanged': True, 'ts': time.time()}
        snapshot = await self.snapshot(changed if self.snapshot_cache is not None else set(SOURCES))
        # Remember sequences only after a successful read, so a failure is retried.
        self.sequences = sequences
        self.snapshot_cache = snapshot
        return snapshot

    async def snapshot(self, changed=SOURCES):
        peer = self.peer
        if 'KV_CPEER_PRESENCE' in changed or not self.presence:
            self.presence = [presence_record(entry) for entry in await peer.presence_list()]
        presence = self.presence
        if 'CPEER_MSG' in changed or not self.totals:
            self.totals = await self.thread_counts()
        counts = self.totals
        rereads = 0
        for key, count in counts.items():
            # Re-read only threads that changed; thread() verifies every message.
            if self.counts.get(key) == count or rereads >= MAX_REREADS:
                continue
            rereads += 1
            self.counts[key] = count  # also on failure: a bad thread is not retried every cycle
            try:
                messages = [message_record(env) for env in await peer.thread(*key)]
            except Exception:  # noqa: BLE001 - one bad thread never blinds the whole view
                continue
            self.threads[key] = messages
            if messages:
                self.verified.add(key)
            else:
                self.verified.discard(key)
        self.threads = {key: value for key, value in self.threads.items() if key in counts}
        self.counts = {key: value for key, value in self.counts.items() if key in counts}
        threads_pending = any(self.counts.get(key) != count for key, count in counts.items())
        messages = sorted((m for thread in self.threads.values() for m in thread),
                          key=lambda m: (m['ts'], m['seq']))[-MAX_MESSAGES:]
        # Only projects seen in verified data: junk subjects cannot steer these reads.
        projects = sorted({m['project'] for m in messages if m['project']} |
                          {p['project'] for p in presence if p['project']})
        wanted = projects[:32]
        known = set(self.handoffs) | set(self.decisions)
        if 'KV_CPEER_LOG' not in changed and set(wanted) <= known and not self.log_failed:
            # Projects that left the view drop their handoffs and decisions.
            self.handoffs = {p: v for p, v in self.handoffs.items() if p in wanted}
            self.decisions = {p: v for p, v in self.decisions.items() if p in wanted}
            self.pending = threads_pending
            return self._snapshot(presence, messages, counts, self.handoffs, self.decisions)
        handoffs, decisions, failed = {}, {}, set()
        for project in wanted:
            try:
                key, _text = await peer.handoff_latest(project)
                handoffs[project] = {'key': clean(key, 200, False)}
            except Exception as error:  # noqa: BLE001
                # context-peer raises NotFoundError (a CpeerError) when a project has no handoff yet.
                if type(error).__name__ not in ('NotFoundError', 'LookupError'):
                    failed.add(project)  # not verifiable now: keep the last value, retry next cycle
                    if project in self.handoffs:
                        handoffs[project] = self.handoffs[project]
            try:
                decisions[project] = newest_per_slug(await peer.decision_list(project))
            except Exception:  # noqa: BLE001
                failed.add(project)
                decisions[project] = self.decisions.get(project, [])
        budget_decisions(decisions)
        self.handoffs, self.decisions, self.log_failed = handoffs, decisions, failed
        self.pending = threads_pending or bool(failed)
        return self._snapshot(presence, messages, counts, handoffs, decisions)

    def _snapshot(self, presence, messages, counts, handoffs, decisions):
        return {'v': 1, 'status': 'ok', 'ts': time.time(), 'identity': self.cfg.agent, 'role': self.cfg.role,
                'agents': trusted_identities(self.cfg.trusted_keys), 'presence': presence,
                'messages': messages, 'handoffs': handoffs, 'decisions': decisions,
                'threads': len(counts), 'rejected': self.peer.rejected_summary()}


def next_interval(idle_cycles, rng=random.random):
    """10 s right after a change; 30, 60, then 120 s while idle; +/-10 % jitter."""
    base = ACTIVE_INTERVAL if idle_cycles == 0 else IDLE_INTERVALS[min(idle_cycles, len(IDLE_INTERVALS)) - 1]
    return base * (0.9 + 0.2 * rng())


def watch_parent_pipe():
    """Exit when the parent closes our stdin (set by tiamos's WSL launch, where getppid cannot see it)."""
    import threading

    def wait_for_end():
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except (OSError, ValueError):
            pass
        os._exit(0)

    threading.Thread(target=wait_for_end, daemon=True).start()


def default_environment():
    """tiamos's own observer configuration when the caller does not name one (WSL2 launches)."""
    base = Path.home() / '.config/tiamos/context-peer'
    os.environ.setdefault('CPEER_CONFIG', str(base / 'config.toml'))
    os.environ.setdefault('CPEER_STATE_DIR', str(base / 'state'))


async def run():
    default_environment()
    if os.environ.get('TIAMOS_PARENT_PIPE') == '1':
        watch_parent_pipe()
    from context_peer import config as config_module
    from context_peer.client import Peer
    parent = os.getppid()
    backoff = 5.0
    while os.getppid() == parent:  # the parent (tiamos) exited: stop
        try:
            cfg = config_module.load(Path(os.environ['CPEER_CONFIG']))
            if cfg.role != 'observer':
                emit({'v': 1, 'status': 'error', 'ts': time.time(),
                      'error': 'tiamos only connects with an observer (read-only) identity.'})
                return
            async with Peer(cfg) as peer:  # one long-lived connection
                reader = Reader(peer, cfg)
                backoff = 5.0
                idle = 0
                while os.getppid() == parent:
                    record = await reader.cycle()
                    emit(record)
                    idle = 0 if reader.pending or not record.get('unchanged') else idle + 1
                    await asyncio.sleep(next_interval(idle))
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
