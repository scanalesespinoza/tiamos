"""Optional context-peer network view model (read-only).

tiamos never imports context_peer. When an observer identity is installed, a
helper (context_peer_bridge.py) runs in tiamos's own virtual environment and
prints verified snapshots as JSON lines. This module supervises that helper,
validates every snapshot as untrusted input (types, sizes, characters) and
derives what the observatory draws: participating agents, an activity feed and
a per-issue status computed deterministically from protocol messages.
Without configuration it does nothing at all.

Source interface: tiamos depends only on the snapshot schema (version 1: presence, messages,
handoffs, decisions, identity, role; or a heartbeat line) printed by a helper. The hub reader
is one source; a reader of per-node signed logs (leaderless factory, context-peer #28) can
replace it by printing the same schema, selected with TIAMOS_CPEER_BRIDGE. Views never assume
a single central hub: hosts come from per-instance presence, and the administrator is a role.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

HOME = Path.home()
CONFIG = Path(os.environ.get('TIAMOS_CPEER_CONFIG') or HOME / '.config/tiamos/context-peer/config.toml')
PYTHON = Path(os.environ.get('TIAMOS_CPEER_PYTHON') or HOME / '.local/share/tiamos/context-peer/venv/bin/python')
BRIDGE = Path(os.environ.get('TIAMOS_CPEER_BRIDGE') or Path(__file__).resolve().parent / 'context_peer_bridge.py')
# Windows: context-peer runs only inside WSL2 (it needs POSIX permissions for its credentials). The WSL
# installer writes this marker on the Windows side; without it tiamos never starts WSL.
WSL_MARKER = HOME / '.config/tiamos/context-peer/wsl.json'
WSL_DISTRO = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', re.A)
# Fixed text (no untrusted input): the reader and its environment live in the WSL user's home.
# TIAMOS_PARENT_PIPE: the reader exits when tiamos closes its stdin (wsl.exe relays the close), so a
# killed wsl.exe never leaves a reader holding a hub connection.
WSL_SCRIPT = ('TIAMOS_PARENT_PIPE=1 exec "$HOME/.local/share/tiamos/context-peer/venv/bin/python" -I '
              '"$HOME/.local/share/tiamos/context-peer/context_peer_bridge.py"')
MAX_LINE = 4 * 1024 * 1024
# Above the helper's longest idle interval (120 s plus jitter): heartbeats keep data fresh.
STALE_AFTER = 300
PRESENCE_TTL = 15 * 60
# 'listening' (blocked in a fetch, waiting for messages) comes with per-instance presence (context-peer #22).
# 'resting' (usage limit or manual rest, with a UTC deadline) comes from context-peer #30.
STATES = ('working', 'waiting-review', 'blocked', 'idle', 'listening', 'resting')
MAX_INSTANCES = 16
# Blocked first: it usually needs attention, and a working sibling must not hide it.
STATE_PRIORITY = {'blocked': 0, 'working': 1, 'waiting-review': 2, 'listening': 3, 'resting': 4, 'idle': 5}
# context-peer's public provider label: never a login, account id or secret.
ACCOUNT = re.compile(r'^(?:openai|google|qwen|local|anthropic)(?:-[a-z][a-z0-9-]{0,11})?$', re.A)
# Extended presence times are UTC ISO 8601 exactly as context-peer writes them.
UTC_TIME = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{6})?Z', re.A)
REST_REASONS = ('usage-limit', 'manual')
# A worker that could not confirm its child stopped posts this; the agent stays blocked until cleared.
# The whole body, exactly as context-peer's guard_child writes it: "<message uuid>: child-exit-unconfirmed pid=N".
UNSAFE_EXIT = re.compile(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}'
                         r': child-exit-unconfirmed pid=([1-9][0-9]{0,9})', re.A)
MAX_UNSAFE = 64
HOST = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$')  # ASCII only: no look-alike labels
INSTANCE = re.compile(r'^[0-9a-f]{8}$')
CLOCK_SKEW = 60
MESSAGE_TYPES = ('claim', 'release', 'handoff-ready', 'review-request', 'review-result', 'question',
                 'answer', 'blocked', 'ack', 'note')
VERDICTS = ('approve', 'changes-requested', 'comment')
# Control characters, ANSI/bidi overrides and line separators never reach Tk.
UNSAFE = re.compile('[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\u2028\u2029]')
TOKEN = re.compile(r'^[\w.:@*-]{1,120}$')


def text(value, limit, multiline=False):
    """Plain, bounded, inert text from an untrusted value (defence in depth)."""
    value = UNSAFE.sub('\ufffd', str(value or ''))
    if not multiline:
        value = ' '.join(value.split())
    return value if len(value) <= limit else value[:limit - 1] + '…'


def token(value, fallback=''):
    """An identifier only when it already is a well-formed string (never coerced)."""
    return value if isinstance(value, str) and TOKEN.match(value) else fallback


def parse_ts(value):
    try:
        stamp = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.timezone.utc)
    return stamp.timestamp()


def utc_time(value):
    """A timestamp from a UTC ISO 8601 value exactly as context-peer writes it, else None.

    Like upstream's valid_time: the value must round-trip through isoformat (no
    fraction, or exactly six digits that are not all zero).
    """
    if not isinstance(value, str) or not UTC_TIME.fullmatch(value):
        return None
    try:
        moment = dt.datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(dt.timezone.utc)
    except ValueError:
        return None
    return moment.timestamp() if moment.isoformat().replace('+00:00', 'Z') == value else None


def validate(raw, now=None):
    """A clean snapshot from one helper line, or None when it is not acceptable."""
    now = time.time() if now is None else now
    if not isinstance(raw, dict) or raw.get('v') != 1 or raw.get('status') not in ('ok', 'error'):
        return None
    if raw['status'] == 'error':
        return {'status': 'error', 'error': text(raw.get('error'), 120), 'received': now}
    if raw.get('unchanged') is True:
        # The helper checked the hub and nothing moved: keep the snapshot, refresh its age.
        return {'status': 'heartbeat', 'received': now}
    def items(key, kind):
        value = raw.get(key)
        return value if isinstance(value, kind) else kind()
    presence = []
    for entry in items('presence', list):
        if not isinstance(entry, dict) or not token(entry.get('agent')):
            continue
        status = entry.get('status') if entry.get('status') in STATES else 'idle'
        presence.append({'agent': token(entry['agent']), 'status': status,
                         'project': token(entry.get('project')), 'note': text(entry.get('note'), 200),
                         'at': parse_ts(entry.get('ts')),
                         # Optional per-instance fields (requested from context-peer); absent today.
                         'host': entry['host'] if isinstance(entry.get('host'), str) and HOST.fullmatch(entry['host']) else '',
                         'instance': entry['instance'] if isinstance(entry.get('instance'), str)
                         and INSTANCE.fullmatch(entry['instance']) else '',
                         # Extended presence (context-peer #30); absent in older records.
                         'account': entry['account'] if isinstance(entry.get('account'), str)
                         and ACCOUNT.fullmatch(entry['account']) else '',
                         'until': utc_time(entry.get('until')) if status == 'resting' else None,
                         'reason': entry['reason'] if status == 'resting' and entry.get('reason') in REST_REASONS else '',
                         'started': utc_time(entry.get('started')) if status == 'working' else None,
                         'thread': token(entry.get('thread')) if status == 'working' else ''})
    messages = []
    for item in items('messages', list)[-400:]:
        if not isinstance(item, dict) or item.get('type') not in MESSAGE_TYPES or not token(item.get('from')):
            continue
        refs = item.get('refs') if isinstance(item.get('refs'), list) else []
        refs = [text(ref, 300) for ref in refs[:8] if isinstance(ref, str)]
        verdict = item.get('verdict') if item.get('verdict') in VERDICTS else None
        seq = item['seq'] if isinstance(item.get('seq'), int) and not isinstance(item.get('seq'), bool) else 0
        messages.append({'id': token(item.get('id')) or f'seq-{seq}-{len(messages)}', 'at': parse_ts(item.get('ts')),
                         'seq': seq,
                         'from': token(item['from']), 'to': token(item.get('to'), '*'),
                         'project': token(item.get('project')), 'thread': token(item.get('thread')),
                         'type': item['type'], 'body': text(item.get('body'), 600, multiline=True),
                         'refs': refs, 'reply_to': token(item.get('reply_to')) or None, 'verdict': verdict})
    messages.sort(key=lambda m: (m['at'] or 0, m['seq']))
    handoffs = {token(p): text(h.get('key'), 200) for p, h in items('handoffs', dict).items()
                if token(p) and isinstance(h, dict)}
    decisions = {}
    for project, entries in items('decisions', dict).items():
        if token(project) and isinstance(entries, list):
            decisions[token(project)] = [{k: text(v, 8000 if k == 'text' else 120, k == 'text')
                                          for k, v in entry.items() if isinstance(v, str) and token(k)}
                                         for entry in entries[-64:] if isinstance(entry, dict)]
    return {'status': 'ok', 'received': now, 'identity': token(raw.get('identity'), '?'),
            'role': token(raw.get('role'), '?'), 'agents': [token(a) for a in items('agents', list) if token(a)][:64],
            'presence': presence, 'messages': messages, 'handoffs': handoffs, 'decisions': decisions,
            'threads': raw['threads'] if isinstance(raw.get('threads'), int) and not isinstance(raw.get('threads'), bool) else 0,
            'rejected': rejected_count(raw.get('rejected'))}


def rejected_count(summary):
    """How many items failed verification, from the library's summary line."""
    found = re.search(r'(\d+)', str(summary or ''))
    return int(found.group(1)) if found else 0


def agents_view(snapshot, now=None):
    """Every participating agent: fresh presence first, otherwise its last verified message."""
    now = time.time() if now is None else now
    if not snapshot or snapshot.get('status') != 'ok':
        return []
    names = set(snapshot['agents']) | {p['agent'] for p in snapshot['presence']} | \
        {m['from'] for m in snapshot['messages']}
    names.discard(snapshot.get('identity'))
    def fresh(at):
        # A timestamp from the future is not fresh: it would pin a state for as long as it lies.
        return bool(at) and -CLOCK_SKEW <= now - at <= PRESENCE_TTL

    presence = {}
    instances = {}
    for entry in sorted(snapshot['presence'], key=lambda e: -(e['at'] or 0)):
        fresh_entry = fresh(entry['at'])
        known = instances.setdefault(entry['agent'], {}) if entry['instance'] else {}
        # Distinct instance ids, newest first, capped: duplicates cannot evict a real instance.
        if fresh_entry and entry['instance'] and entry['instance'] not in known and len(known) < MAX_INSTANCES:
            known[entry['instance']] = entry
        current = presence.get(entry['agent'])
        # The agent shows its most active fresh entry: any instance working means working.
        if current is None or (fresh_entry and (not fresh(current['at'])
                                                or STATE_PRIORITY[entry['status']] < STATE_PRIORITY[current['status']])):
            presence[entry['agent']] = entry
    last = {}
    for message in snapshot['messages']:
        last[message['from']] = message
    unsafe = unsafe_exits(snapshot)
    agents = []
    for name in names:
        entry, message = presence.get(name), last.get(name)
        live_presence = entry and fresh(entry['at'])
        # Without fresh presence, a recent verified message still proves activity.
        recent = message and fresh(message['at'])
        state = entry['status'] if live_presence else 'messaging' if recent else 'offline' if message or entry else 'unknown'
        if name in unsafe:
            state = 'blocked'  # sticky: a later presence never hides an unconfirmed child exit
        live = list(instances.get(name, {}).values())
        host_counts = {}
        for item in live:
            if item['host']:
                host_counts[item['host']] = host_counts.get(item['host'], 0) + 1
        hosts = sorted(host_counts)
        sent = [m['at'] for m in snapshot['messages'] if m['from'] == name and m['at'] and m['at'] <= now + CLOCK_SKEW]
        mode, source = activity_mode(state, max(sent, default=None), now)
        if name in unsafe:
            source = 'proceso hijo sin confirmar'
        agents.append({'agent': name, 'human': name == 'human', 'state': state,
                       'mode': mode, 'mode_source': source,
                       # Instances and hosts are known only when presence carries them per instance.
                       'instances': len(live) or None,
                       'hosts': hosts, 'host_counts': host_counts,
                       'project': (entry or {}).get('project') or (message or {}).get('project', ''),
                       'note': entry['note'] if live_presence else '',
                       'presence_at': entry['at'] if entry else None,
                       'account': (entry or {}).get('account', ''),
                       'rest_until': entry['until'] if live_presence and entry['status'] == 'resting' else None,
                       'rest_reason': entry['reason'] if live_presence and entry['status'] == 'resting' else '',
                       'task_thread': entry['thread'] if live_presence and entry['status'] == 'working' else '',
                       'task_started': entry['started'] if live_presence and entry['status'] == 'working' else None,
                       'unsafe': unsafe.get(name),
                       'last_message': message, 'last_at': max(filter(None, [(entry or {}).get('at'),
                                                                          (message or {}).get('at')]), default=None)})
    order = {'working': 0, 'waiting-review': 1, 'blocked': 2, 'listening': 3, 'resting': 4, 'messaging': 5,
             'idle': 6, 'offline': 7, 'unknown': 8}
    return sorted(agents, key=lambda a: (a['human'], order[a['state']], -(a['last_at'] or 0), a['agent']))


WORKING_WINDOW = 5 * 60
UNSAFE_CLEARS = ('release', 'ack')
HUMAN_CLEARS = ('answer', 'release', 'ack')


def open_unsafe(messages, carried=()):
    """Unconfirmed child exits still open, as report dicts (bounded).

    A report is a signed ``blocked`` whose whole body is context-peer's
    ``<uuid>: child-exit-unconfirmed pid=N``. It stays open until a later
    message on the same thread, in hub order (``seq``), clears it: a release or
    ack from the reporting agent, or an answer, release or ack from the human
    addressed to that agent or replying to the report. Presence never clears it.
    ``carried`` holds reports from earlier snapshots, so a report that left the
    newest-messages window stays open until it is actually cleared.
    """
    reports = {(r['agent'], r['project'], r['thread']): dict(r) for r in carried}
    for message in sorted(messages, key=lambda m: m['seq']):
        match = UNSAFE_EXIT.fullmatch(message['body']) if message['type'] == 'blocked' else None
        if match:
            key = (message['from'], message['project'], message['thread'])
            if key not in reports or message['seq'] >= reports[key]['seq']:
                reports[key] = {'agent': message['from'], 'project': message['project'], 'thread': message['thread'],
                                'pid': int(match.group(1)), 'at': message['at'], 'seq': message['seq'],
                                'id': message['id']}
            continue
        for key, report in list(reports.items()):
            if (report['project'], report['thread']) != (message['project'], message['thread']) \
                    or message['seq'] <= report['seq']:
                continue
            own = message['from'] == report['agent'] and message['type'] in UNSAFE_CLEARS
            human = message['from'] == 'human' and message['type'] in HUMAN_CLEARS and \
                (message['to'] == report['agent'] or message['reply_to'] == report['id'])
            if own or human:
                del reports[key]
    return sorted(reports.values(), key=lambda r: -r['seq'])[:MAX_UNSAFE]


def unsafe_exits(snapshot):
    """The newest open unconfirmed child exit per agent."""
    reports = snapshot.get('unsafe_open')
    if reports is None:
        reports = open_unsafe(snapshot['messages'])
    result = {}
    for report in reports:
        if report['agent'] not in result or report['seq'] > result[report['agent']]['seq']:
            result[report['agent']] = report
    return result


def activity_mode(state, last_sent, now):
    """Working, waiting for messages, blocked or offline, and where that comes from.

    Fresh presence is authoritative. Without it, an agent that sent a verified
    message in the last five minutes is shown working, and within the presence
    TTL waiting; both are labelled as derived from messages.
    """
    if state == 'working':
        return 'working', 'presencia'
    if state == 'listening':  # only this presence state means blocked in a fetch for messages
        return 'waiting', 'presencia'
    if state == 'waiting-review':
        return 'review', 'presencia'
    if state == 'idle':
        return 'idle', 'presencia'
    if state == 'blocked':
        return 'blocked', 'presencia'
    if state == 'resting':
        return 'resting', 'presencia'
    if last_sent and now - last_sent <= WORKING_WINDOW:
        return 'working', 'según mensajes'
    if last_sent and now - last_sent <= PRESENCE_TTL:
        return 'waiting', 'según mensajes'
    return 'offline', ''


def activity_strip(messages, agent, now, window=7200, buckets=24):
    """Messages sent and received by ``agent`` per time bucket, oldest first."""
    sent, received = [0] * buckets, [0] * buckets
    size = window / buckets
    for message in messages:
        at = message['at']
        if not at or not 0 <= now - at < window:
            continue
        index = min(buckets - 1, int((at - (now - window)) // size))
        if message['from'] == agent:
            sent[index] += 1
        elif message['to'] == agent or message['to'] in ('*', '_all'):
            received[index] += 1
    return sent, received


LOCAL_WORKING = ('working', 'tool_wait', 'delegated')


def local_host():
    return socket.gethostname().split('.')[0] or 'este equipo'


def local_instances(chats):
    """Running local CLI instances per provider, by what each is doing now.

    ``chats`` are the sessions tiamos observes on this computer (including
    elevated ones). Closed CLIs are not running and are not counted.
    """
    from session_status import status_code
    providers = {}
    for chat in chats:
        # A closed CLI is not running, even while observation is unavailable.
        if (chat.get('terminal') or {}).get('live') is False:
            continue
        code = status_code(chat)
        if code == 'closed':
            continue
        provider = chat.get('provider') if chat.get('provider') in ('claude', 'codex') else 'otro'
        counts = providers.setdefault(provider, {'total': 0, 'working': 0, 'input': 0, 'waiting': 0, 'unknown': 0,
                                                 'states': []})
        kind = ('working' if code in LOCAL_WORKING else 'input' if code == 'input'
                else 'unknown' if code in ('unknown', 'unavailable') else 'waiting')
        counts['total'] += 1
        counts[kind] += 1
        counts['states'].append(kind)
    for counts in providers.values():
        order = {'working': 0, 'input': 1, 'waiting': 2, 'unknown': 3}
        counts['states'].sort(key=order.get)
    return providers


ISSUE_THREAD = re.compile(r'^(?P<prefix>[\w-]+?)-(?P<number>\d{1,7})$')
PULL = re.compile(r'https://github\.com/[\w.-]+/[\w.-]+/pull/\d+')


def issue_status(messages):
    """Per-issue state from protocol messages only (claim, review, release, ...), oldest first.

    Deterministic and advisory: GitHub remains the source of truth for
    ownership, review and merge state.
    """
    threads = {}
    for message in messages:
        if ISSUE_THREAD.match(message['thread'] or ''):
            threads.setdefault((message['project'], message['thread']), []).append(message)
    issues = {}
    for (project, thread), items in threads.items():
        prefix = ISSUE_THREAD.match(thread)['prefix']
        # An issue thread is <project>-<N>, or <repo>-<N> whose refs point at that repository;
        # "contributor-batch-1406" and similar names are not issues.
        if prefix != project and not any(f'/{prefix}/' in ref for m in items for ref in m['refs']):
            continue
        for message in items:
            _apply(issues, message)
    return sorted(issues.values(), key=lambda i: -(i['updated'] or 0))


def _apply(issues, message):
    match = ISSUE_THREAD.match(message['thread'])
    issue = issues.setdefault((message['project'], message['thread']), {
        'project': message['project'], 'thread': message['thread'], 'number': int(match['number']),
        'state': 'abierto', 'owner': '', 'reviewer': '', 'pull': '', 'verdict': '', 'updated': None,
        'blocked_by': '', 'pending_question': False, 'messages': 0})
    kind, sender = message['type'], message['from']
    issue['messages'] += 1
    issue['updated'] = message['at'] or issue['updated']
    pull = next((m.group(0) for ref in message['refs'] for m in [PULL.search(ref)] if m), '')
    if pull:
        issue['pull'] = pull
    if kind == 'claim':
        issue.update(state='reclamado', owner=sender, blocked_by='')
    elif kind == 'release':
        issue.update(state='liberado', owner='', reviewer='', blocked_by='')
    elif kind == 'review-request':
        issue.update(state='en revisión', reviewer=message['to'] if message['to'] != '*' else '', verdict='')
    elif kind == 'review-result':
        issue.update(state='revisado', verdict=message['verdict'] or 'resultado recibido')
    elif kind == 'blocked':
        issue.update(state='bloqueado', blocked_by=sender)
    elif kind == 'handoff-ready':
        issue['state'] = 'handoff listo' if issue['state'] != 'liberado' else issue['state']
    if kind == 'question':
        issue['pending_question'] = True
    elif kind == 'answer':
        issue['pending_question'] = False


def ago(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return 'hace instantes'
    if seconds < 3600:
        return f'hace {seconds // 60} min'
    if seconds < 86400:
        return f'hace {seconds // 3600} h'
    return f'hace {seconds // 86400} d'


# Only what the helper needs: never the desktop's tokens or agent sockets.
ENV_ALLOW = ('HOME', 'PATH', 'LANG', 'LANGUAGE', 'TZ', 'SSL_CERT_FILE', 'SSL_CERT_DIR', 'TMPDIR')
# What wsl.exe itself needs on Windows. WSLENV is never passed, so no Windows variable reaches WSL.
WINDOWS_ENV_ALLOW = ('SYSTEMROOT', 'WINDIR', 'PATHEXT', 'COMSPEC', 'USERPROFILE', 'LOCALAPPDATA',
                     'APPDATA', 'TEMP', 'TMP', 'SYSTEMDRIVE')


def wsl_distro(marker=None):
    """The WSL distribution named by the installer's marker: '' for the default one, None without a valid marker."""
    marker = marker or WSL_MARKER
    try:
        with open(marker, 'rb') as stream:
            raw = stream.read(4097)
        data = json.loads(raw.decode('utf-8-sig')) if len(raw) <= 4096 else None
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1:
        return None
    distro = data.get('distro', '')
    if not isinstance(distro, str):
        return None
    return distro if distro == '' or WSL_DISTRO.fullmatch(distro) else None


def wsl_executable():
    """wsl.exe by absolute path: never a file of that name in the app directory or the working directory."""
    return os.path.join(os.environ.get('SYSTEMROOT') or r'C:\Windows', 'System32', 'wsl.exe')


def wsl_command(distro):
    return [wsl_executable()] + (['-d', distro] if distro else []) + ['--cd', '~', '--exec', 'sh', '-c', WSL_SCRIPT]


class PeerNetwork:
    """Supervise the read-only helper: restart it with backoff; never block the UI thread."""

    def __init__(self, config=CONFIG, python=PYTHON, bridge=BRIDGE, backoff=5.0, wsl='auto'):
        self.config, self.python, self.bridge = Path(config), Path(python), Path(bridge)
        # None: a local helper. A string: run the helper in that WSL distribution ('' = default).
        # 'auto' follows the installer's marker on Windows, and only for the default local paths.
        if wsl == 'auto':
            defaults = (self.config, self.python, self.bridge) == (Path(CONFIG), Path(PYTHON), Path(BRIDGE))
            wsl = wsl_distro() if os.name == 'nt' and defaults else None
        self.wsl = wsl
        self.initial_backoff = backoff
        self.process = None
        self.snapshot = None
        self.last_ok = None
        self.error = None
        self.version = 0
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.supervisor = None
        self.restarts = 0
        self.oversized = False

    def configured(self):
        if self.wsl is not None:
            return os.path.isfile(wsl_executable())
        return self.config.is_file() and self.python.is_file() and self.bridge.is_file()

    def command(self):
        if self.wsl is not None:
            return wsl_command(self.wsl)
        return [str(self.python), '-I', str(self.bridge)]

    def environment(self):
        if self.wsl is not None:
            # The reader finds its configuration in the WSL home; no Windows variable (not even PATH,
            # which WSL would append to the Linux PATH) is forwarded beyond what wsl.exe needs.
            env = {key: value for key, value in os.environ.items() if key.upper() in WINDOWS_ENV_ALLOW}
            env['PATH'] = os.path.join(os.environ.get('SYSTEMROOT') or r'C:\Windows', 'System32')
            return env
        env = {key: value for key, value in os.environ.items() if key in ENV_ALLOW or key.startswith('LC_')}
        env.update(CPEER_CONFIG=str(self.config), CPEER_STATE_DIR=str(self.config.parent / 'state'))
        return env

    def start(self):
        if self.supervisor or not self.configured():
            return False
        self.supervisor = threading.Thread(target=self._supervise, daemon=True)
        self.supervisor.start()
        return True

    def _supervise(self):
        backoff = self.initial_backoff
        while not self.closed.is_set():
            try:
                process = subprocess.Popen(self.command(),
                                           stdin=subprocess.PIPE if self.wsl is not None else subprocess.DEVNULL,
                                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                           env=self.environment(), start_new_session=os.name != 'nt',
                                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            except OSError as error:
                with self.lock:
                    self.error = type(error).__name__
                    self.version += 1
            else:
                with self.lock:
                    self.process = process
                delivered = self._read(process)
                if delivered:
                    backoff = self.initial_backoff  # it delivered data: the next failure retries quickly
                self._stop(process)
                if not delivered and not self.closed.is_set() and self.error is None:
                    # A helper that exits without a line (missing WSL distribution, reader or client)
                    # is an error to show, not an endless "connecting". A reported error is kept.
                    with self.lock:
                        code = process.returncode
                        self.error = (f'WSL: lector no disponible (código {code})' if self.wsl is not None
                                      else f'el lector terminó sin datos (código {code})')
                        self.version += 1
            if self.closed.wait(backoff):
                break
            self.restarts += 1
            backoff = min(120.0, backoff * 2)

    def _read(self, process):
        delivered = False
        stream = process.stdout
        while True:
            try:
                line = stream.readline(MAX_LINE + 1)
            except (OSError, ValueError):  # closed by close() while reading
                break
            if not line:
                break
            if len(line) > MAX_LINE:
                with self.lock:  # never show a frozen snapshot as fresh
                    self.error, self.oversized = 'SnapshotTooLarge', True
                    self.version += 1
                continue
            try:
                snapshot = validate(json.loads(line))
            except Exception:  # noqa: BLE001 - any malformed line is skipped, the reader lives on
                continue
            if snapshot is None:
                continue
            with self.lock:
                if snapshot['status'] == 'ok':
                    # Open unsafe reports survive the newest-messages window until they are cleared.
                    snapshot['unsafe_open'] = open_unsafe(snapshot['messages'],
                                                          (self.snapshot or {}).get('unsafe_open') or ())
                    self.last_ok, self.snapshot, self.error = snapshot['received'], snapshot, None
                    self.oversized = False
                    delivered = True
                    self.version += 1
                elif snapshot['status'] == 'heartbeat':
                    # A heartbeat confirms the helper's cache, which an oversized line never reached.
                    if self.snapshot is not None and not self.oversized:
                        self.last_ok, self.error = snapshot['received'], None
                        delivered = True
                else:
                    self.error = snapshot['error']
                    self.version += 1
        return delivered

    def status(self, now=None):
        now = time.time() if now is None else now
        if not self.configured():
            return {'state': 'disabled', 'text': 'context-peer no configurado' +
                    (' (en Windows se lee desde WSL2; ver README)' if os.name == 'nt' else '')}
        with self.lock:
            snapshot, last_ok, error = self.snapshot, self.last_ok, self.error
        if error and not snapshot:
            return {'state': 'error', 'text': f'Sin conexión con el hub ({error}); reintentando'}
        if not snapshot:
            return {'state': 'connecting', 'text': 'Conectando con el hub de context-peer…'}
        age = now - last_ok
        if age > STALE_AFTER or error:
            return {'state': 'stale', 'text': f'Datos de context-peer sin actualizar ({ago(age)})'}
        return {'state': 'ok', 'text': f"Conectado como {snapshot['identity']} ({snapshot['role']}) · "
                                       f"{len(snapshot['messages'])} mensajes verificados · {ago(age)}"}

    @staticmethod
    def _stop(process):
        if process.stdin is not None:
            try:
                process.stdin.close()  # the WSL reader exits on end of input (TIAMOS_PARENT_PIPE)
            except OSError:
                pass
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        try:
            process.stdout.close()
        except (OSError, ValueError):
            pass

    def close(self):
        self.closed.set()
        with self.lock:
            process, self.process = self.process, None
        if process:
            self._stop(process)
        if self.supervisor:
            self.supervisor.join(timeout=5)


# Factory supervision (read-only). Decisions are free text written by agents: only explicit,
# fixed patterns are extracted ("Stage N", "administrator: X"); everything else is shown verbatim.
DECISION_KEY = re.compile(r'^(?P<project>[\w-]+)\.decision\.(?P<stamp>\d{8}T\d{9}Z)\.(?P<slug>[a-z0-9-]+)\.(?P<author>[\w-]+)$')
STAGE_LINE = re.compile(r'^\s*[-*]\s*Stage\s+(?P<number>\d{1,2})(?P<now>,\s*now)?\s*:\s*(?P<text>.*)$', re.I)
STAGE_REF = re.compile(r'\bstage\s+(\d{1,2})\b', re.I)
ADMINISTRATOR = re.compile(r'(?<!former )(?<!previous )\badministrator:\s*([A-Za-z0-9_-]{1,64})', re.I)
NO_ONE = ('none', 'null', 'nobody', 'nadie', 'ninguno')
APPROVAL = re.compile(r'\b(approv\w*|aprob\w*|authori[sz]\w*|autoriz\w*|sergio)\b', re.I)


def latest_decision(decisions, slug, now=None):
    """The newest verified decision with ``slug``.

    Within a project the list order is the stream order, which decides; the key timestamp is
    chosen by the writer and is only informational. Across projects the signed ``ts`` decides,
    and future-dated entries are ignored, as context-peer's own readers do.
    """
    now = time.time() if now is None else now
    best = None
    for rank, (project, items) in enumerate((decisions or {}).items()):
        candidate = None
        for item in items:  # stream order: the last match is the newest in this project
            match = DECISION_KEY.match(item.get('key', ''))
            at = parse_ts(item.get('ts'))
            if match and match['slug'] == slug and not (at and at > now + CLOCK_SKEW):
                candidate = (at or 0, rank, dict(item, project=project, author=match['author']))
        if candidate and (best is None or candidate[:2] > best[:2]):
            best = candidate
    return best[2] if best else None


def factory_view(snapshot, now=None):
    """Administrator role, WIP stage, plan stages and tasks per agent, from verified data only."""
    now = time.time() if now is None else now
    if not snapshot or snapshot.get('status') != 'ok':
        return None
    plan = latest_decision(snapshot['decisions'], 'factory-master-plan', now)
    wip = latest_decision(snapshot['decisions'], 'factory-wip', now)
    leaderless = latest_decision(snapshot['decisions'], 'factory-leaderless', now)
    stages, current, seen = [], None, set()
    for line in (plan or {}).get('text', '').splitlines():
        match = STAGE_LINE.match(line)
        if match and int(match['number']) not in seen:
            number = int(match['number'])
            seen.add(number)  # a repeated stage number (an older list in the same plan) draws once
            stages.append({'number': number, 'text': text(match['text'], 200)})
            if match['now']:
                current = number
    if wip:
        found = STAGE_REF.search(wip.get('text', ''))
        if found:
            current = int(found.group(1))  # the newest WIP decision states the active stage
    admin = None
    for source in (wip, plan):
        found = ADMINISTRATOR.search((source or {}).get('text', ''))
        if found and found.group(1).lower() not in NO_ONE:
            admin = found.group(1)
            break
    agents = {a['agent']: a for a in agents_view(snapshot, now)}
    admin_present = bool(admin and agents.get(admin, {}).get('state') in
                         ('working', 'waiting-review', 'blocked', 'listening', 'idle', 'messaging'))
    return {'administrator': admin, 'administrator_present': admin_present,
            # A resting administrator is not acting: shown as resting, not present.
            'administrator_state': agents.get(admin, {}).get('state') if admin else None,
            'leaderless': leaderless, 'wip': wip, 'plan': plan, 'stages': stages, 'current_stage': current,
            'tasks': agent_tasks(snapshot['messages'], now)}


TASK_TYPES = ('claim', 'handoff-ready', 'review-request', 'review-result', 'blocked', 'release')
OPEN_TYPES = ('claim', 'handoff-ready', 'review-request', 'blocked')  # review-result and release close
ACTIVE_WINDOW = 24 * 3600


def agent_tasks(messages, now=None):
    """Per agent, its open threads: the latest claim / handoff-ready / review / blocked it sent.

    A thread closes for an agent when its latest task message there is a release.
    Blocked items addressed to the human or mentioning an approval are flagged.
    """
    now = time.time() if now is None else now
    latest, reviewed = {}, {}
    for message in messages:
        if message['type'] in TASK_TYPES:
            latest[(message['from'], message['project'], message['thread'])] = message
        if message['type'] == 'review-result' and message['to'] not in ('*', '_all'):
            # A review result addressed to the author answers the author's review request.
            reviewed[(message['to'], message['project'], message['thread'])] = message['at'] or 0
    tasks = {}
    for (agent, project, thread), message in latest.items():
        if message['type'] not in OPEN_TYPES:
            continue
        if message['type'] == 'review-request' and reviewed.get((agent, project, thread), -1) >= (message['at'] or 0):
            continue
        blocked = message['type'] == 'blocked'
        approval = blocked and (message['to'] == 'human' or bool(APPROVAL.search(message['body'])))
        tasks.setdefault(agent, []).append({
            'project': project, 'thread': thread, 'type': message['type'], 'at': message['at'],
            'to': message['to'], 'blocked': blocked, 'needs_approval': approval,
            # A possible approval stays active whatever its age: waiting on the human is the point.
            'stale': not approval and (not message['at'] or now - message['at'] > ACTIVE_WINDOW),
            'summary': text(message['body'].split('\n', 1)[0], 160)})
    for items in tasks.values():
        items.sort(key=lambda t: (t['stale'], not t['needs_approval'], not t['blocked'], -(t['at'] or 0)))
    return tasks
