"""Read-only factory productivity metrics for the observatory's Fábrica view.

The factory publishes one JSON object per day in a local JSON Lines file
(default /var/lib/factory-metrics/daily.jsonl, overridable with
TIAMOS_FACTORY_METRICS). tiamos only reads it: the file is checked with
stat() at most every CHECK_SECONDS while the view is open, and re-parsed only
when its size or modification time changes. Reads are bounded (the last
MAX_BYTES), every field is validated, and unknown fields are ignored. Parsing
is deterministic; nothing is written anywhere.
"""
from __future__ import annotations

import datetime
import json
import math
import os
import re
import stat
import time
from pathlib import Path

DEFAULT_PATH = '/var/lib/factory-metrics/daily.jsonl'
CHECK_SECONDS = 15.0
MAX_BYTES = 256 * 1024
MAX_DAYS = 14
MAX_REPOS = 16
LANES = ('factory', 'contributor')
DAY = re.compile(r'^\d{4}-\d{2}-\d{2}$')
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
# Gate thresholds written in the factory-wip decision (free text, fixed phrases only).
LOAD_LIMIT = re.compile(r'load below (\d{1,3})\s*%', re.I)
MEMORY_FLOOR = re.compile(r'at least (\d{1,3}(?:\.\d+)?)\s*GiB', re.I)
# "the 2026-12-16..18 baseline" or "2026-12-16..2026-12-18".
BASELINE = re.compile(r'(\d{4}-\d{2}-\d{2})\s*\.\.\s*(\d{4}-\d{2}-\d{2}|\d{2})\s+baseline\b', re.I | re.A)
TAKEN = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})$', re.A)
FUTURE_SKEW = 300.0  # seconds a writer's clock may run ahead
# First-pass counts per repository: field -> (total key, passed key). A missing field is no data, never zero.
FIRST_PASS = {'audit': ('audit_first_pass', 'reviewed', 'first_pass'),
              'ci': ('ci_first_pass', 'heads', 'green_first')}


def _number(value, low=0.0, high=1e6):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, int) and not low <= value <= high:
        return None  # checked before float(): huge JSON integers would overflow
    value = float(value)
    return value if math.isfinite(value) and low <= value <= high else None


def _count(value):
    number = _number(value, 0, 1e6)
    return int(number) if number is not None and number == int(number) else None


def _date(value, today):
    """A real calendar date no later than tomorrow (time zones), else None."""
    if not isinstance(value, str) or not DAY.match(value):
        return None
    try:
        date = datetime.date.fromisoformat(value)
    except ValueError:
        return None
    return date if date <= today + datetime.timedelta(days=1) else None


def _taken(value, now):
    """When the record was written, as a timestamp.

    None if absent, not strict ISO 8601 with an explicit offset (a naive time
    cannot be ordered against aware ones), or later than now plus a small skew.
    """
    if not isinstance(value, str) or not TAKEN.match(value):
        return None
    try:
        stamp = datetime.datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return stamp if stamp <= now + FUTURE_SKEW else None


def parse_day(record, today=None, now=None):
    """One validated day, or None. Only known fields with sane types survive."""
    now = time.time() if now is None else now
    today = today or datetime.date.today()
    if not isinstance(record, dict) or _date(record.get('day'), today) is None:
        return None
    host = record.get('host') if isinstance(record.get('host'), dict) else {}
    day = {'day': record['day'], 'taken': _taken(record.get('taken'), now),
           'host': {'cpus': _count(host.get('cpus')), 'load1': _number(host.get('load1'), 0, 1e4),
                    'load15': _number(host.get('load15'), 0, 1e4),
                    'mem_available_gib': _number(host.get('mem_available_gib'), 0, 1e5)},
           'repos': {}}
    repos = record.get('repos') if isinstance(record.get('repos'), dict) else {}
    for name, repo in repos.items():
        if len(day['repos']) >= MAX_REPOS:
            break
        if not isinstance(name, str) or not NAME.match(name) or not isinstance(repo, dict):
            continue
        entry = {}
        for lane in LANES:
            data = repo.get(lane)
            if isinstance(data, dict) and _count(data.get('merged')) is not None:
                entry[lane] = {'merged': _count(data.get('merged')),
                               'lead_h_median': _number(data.get('lead_h_median'), 0, 1e5),
                               'lead_h_p90': _number(data.get('lead_h_p90'), 0, 1e5)}
        issues = repo.get('issues')
        if isinstance(issues, dict):
            entry['issues'] = {'opened': _count(issues.get('opened')), 'closed': _count(issues.get('closed'))}
        for kind, (field, total_key, passed_key) in FIRST_PASS.items():
            data = repo.get(field)
            if isinstance(data, dict):
                total, passed = _count(data.get(total_key)), _count(data.get(passed_key))
                if total is not None and passed is not None and passed <= total:
                    entry[kind] = {'total': total, 'passed': passed}
        day['repos'][name] = entry
    return day


def parse(data, today=None, now=None):
    """Days from JSON Lines bytes, oldest first, one per date.

    A day written more than once (backfills) keeps the record with the newest
    valid "taken" time. A record without a valid one ranks below any record
    that has one; among equals, the later line in the file wins.
    """
    days, ranks = {}, {}
    for index, line in enumerate(data.splitlines()):
        try:
            day = parse_day(json.loads(line), today, now)
        except (ValueError, UnicodeDecodeError, RecursionError, ArithmeticError):
            continue
        if day:
            rank = (day['taken'] if day['taken'] is not None else float('-inf'), index)
            if day['day'] not in ranks or rank > ranks[day['day']]:
                days[day['day']], ranks[day['day']] = day, rank
    return [days[key] for key in sorted(days)][-MAX_DAYS:]


def summarize(day):
    """Totals across repositories for one day."""
    merged = {lane: 0 for lane in LANES}
    weighted, weight, p90 = 0.0, 0, None
    opened = closed = 0
    for repo in day['repos'].values():
        for lane in LANES:
            data = repo.get(lane)
            if data:
                merged[lane] += data['merged']
        factory = repo.get('factory')
        if factory and factory['merged'] and factory['lead_h_median'] is not None:
            weighted += factory['lead_h_median'] * factory['merged']
            weight += factory['merged']
        if factory and factory['merged'] and factory['lead_h_p90'] is not None:
            p90 = max(p90 or 0.0, factory['lead_h_p90'])
        issues = repo.get('issues') or {}
        opened += issues.get('opened') or 0
        closed += issues.get('closed') or 0
    first_pass = {}
    for kind in FIRST_PASS:
        counts = [repo[kind] for repo in day['repos'].values() if kind in repo]
        first_pass[kind] = ((sum(c['passed'] for c in counts), sum(c['total'] for c in counts))
                            if counts else None)  # (passed, total) summed across repositories, or no data
    host = day['host']
    load = (host['load15'] / host['cpus'] * 100) if host['load15'] is not None and host['cpus'] else None
    return {'day': day['day'], 'merged': merged['factory'], 'contributor': merged['contributor'],
            'lead_median': weighted / weight if weight else None, 'lead_p90': p90,
            'opened': opened, 'closed': closed, 'load_pct': load, 'mem_gib': host['mem_available_gib'],
            'repos': {name: (repo.get('factory') or {}).get('merged', 0) for name, repo in day['repos'].items()},
            'audit': first_pass['audit'], 'ci': first_pass['ci']}


def rate(counts):
    """A percentage from (passed, total), or None without data or with no items."""
    return counts[0] / counts[1] * 100 if counts and counts[1] else None


def baseline_window(text):
    """The (first, last) baseline dates written in the WIP decision, or None."""
    match = BASELINE.search(text or '')
    if not match:
        return None
    start, end = match.group(1), match.group(2)
    if len(end) == 2:
        end = start[:8] + end
    try:
        first, last = datetime.date.fromisoformat(start), datetime.date.fromisoformat(end)
    except ValueError:
        return None
    return (first, last) if first <= last and (last - first).days <= 62 else None


def gate(days, wip_text):
    """The stage gate from the WIP decision, checked against the latest day.

    Each check is True, False or None (no threshold published or no data).
    First-pass audit and CI rates on the latest day must not be lower than the
    rate over the baseline window (pooled counts of the days that have data).
    """
    text = wip_text or ''
    load_match, memory_match = LOAD_LIMIT.search(text), MEMORY_FLOOR.search(text)
    load_limit = float(load_match.group(1)) if load_match else None
    memory_floor = float(memory_match.group(1)) if memory_match else None
    rows = [summarize(day) for day in days]
    latest = rows[-1] if rows else None
    previous = rows[-2] if len(rows) > 1 else None
    if latest and previous and (datetime.date.fromisoformat(latest['day'])
                                - datetime.date.fromisoformat(previous['day'])).days != 1:
        previous = None  # a gap: no previous day to compare with
    return {
        'day': latest['day'] if latest else None,
        'throughput': (latest['merged'] > previous['merged']) if latest and previous else None,
        'load_limit': load_limit, 'load_pct': latest['load_pct'] if latest else None,
        'load': (latest['load_pct'] < load_limit) if latest and load_limit is not None
                and latest['load_pct'] is not None else None,
        'memory_floor': memory_floor, 'mem_gib': latest['mem_gib'] if latest else None,
        'memory': (latest['mem_gib'] >= memory_floor) if latest and memory_floor is not None
                  and latest['mem_gib'] is not None else None,
        'first_pass': _first_pass(rows, latest, baseline_window(text)),
    }


def _first_pass(rows, latest, window):
    """Each rate against the baseline window.

    The checked day must come after the window: a day inside it is part of the
    baseline itself, so the check stays unknown ("base en curso"). A window that
    starts before the oldest day read is incomplete and also stays unknown.
    """
    result = {'window': [day.isoformat() for day in window] if window else None, 'status': None}
    latest_day = datetime.date.fromisoformat(latest['day']) if latest else None
    if window and latest_day is not None:
        oldest = datetime.date.fromisoformat(rows[0]['day'])
        if latest_day <= window[1]:
            result['status'] = 'forming'
        elif window[0] < oldest:
            result['status'] = 'incomplete'
    for kind in FIRST_PASS:
        counts_now = latest[kind] if latest else None
        current = rate(counts_now)
        pooled = None
        if window:
            counts = [row[kind] for row in rows
                      if row[kind] and window[0] <= datetime.date.fromisoformat(row['day']) <= window[1]]
            pooled = rate((sum(c[0] for c in counts), sum(c[1] for c in counts))) if counts else None
        comparable = result['status'] is None and current is not None and pooled is not None
        result[kind] = {'rate': current, 'baseline': pooled, 'items': counts_now[1] if counts_now else None,
                        'ok': (current >= pooled - 1e-9) if comparable else None}
    return result


class MetricsFile:
    """The metrics file, re-read only when it changes; stat() at most every CHECK_SECONDS."""

    def __init__(self, path=None, clock=time.monotonic):
        self.path = Path(path or os.environ.get('TIAMOS_FACTORY_METRICS') or DEFAULT_PATH)
        self.clock = clock
        self.checked = None
        self.signature = None
        self.days = []
        self.state = 'unknown'  # ok | missing | unreadable | empty
        self.version = 0

    def read(self):
        now = self.clock()
        if self.checked is not None and now - self.checked < CHECK_SECONDS:
            return self.days
        self.checked = now
        try:
            # O_NONBLOCK: opening a FIFO without a writer must never block the UI thread.
            flags = os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0) | getattr(os, 'O_BINARY', 0)
            fd = os.open(self.path, flags)
        except FileNotFoundError:
            self._set([], 'missing', None)
            return self.days
        except OSError:
            self._set([], 'unreadable', None)
            return self.days
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                self._set([], 'unreadable', None)  # FIFOs, devices and directories are never read
                return self.days
            signature = (info.st_size, info.st_mtime_ns)
            if signature == self.signature:
                return self.days
            with os.fdopen(fd, 'rb') as stream:
                fd = None  # owned by the stream now
                if info.st_size > MAX_BYTES:
                    # One byte earlier, so a line starting exactly at the cut is kept.
                    stream.seek(info.st_size - MAX_BYTES - 1)
                    stream.readline(MAX_BYTES)  # drop the partial first line
                data = stream.read(MAX_BYTES)
        except OSError:
            self._set([], 'unreadable', None)
            return self.days
        finally:
            if fd is not None:
                os.close(fd)
        days = parse(data)
        self._set(days, 'ok' if days else 'empty', signature)
        return self.days

    def _set(self, days, state, signature):
        if (days, state) != (self.days, self.state):
            self.version += 1
        self.days, self.state, self.signature = days, state, signature
