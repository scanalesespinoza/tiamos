"""Dependency-light Claude CLI session validation and bounded transcript reading.

Shared by the desktop app and the root-owned elevated observer, so it must only import
the standard library and session_activity.
"""
from collections import deque
import datetime as dt
import json
import os
import re
from pathlib import Path
import uuid

from session_activity import Activity, category, safe_preview, text_content


FILETIME_EPOCH = 116444736000000000


def linux_start_ticks(pid):
    """Process start time in clock ticks since boot (field 22 of /proc/<pid>/stat)."""
    try:
        stat = Path(f'/proc/{int(pid)}/stat').read_text()
        # The command name may contain spaces or parentheses; fields resume after the last ')'.
        return int(stat[stat.rindex(')') + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def started_with(record, client):
    """procStart is a Windows FILETIME on Windows and boot-relative clock ticks on Linux."""
    proc_start = int(record['procStart'])
    if proc_start >= FILETIME_EPOCH:
        born = (proc_start - FILETIME_EPOCH) / 10000000
        return abs(born - client['created_at']) < .1
    return os.name == 'posix' and proc_start == linux_start_ticks(client['pid'])


def valid_session(record, client):
    try:
        uuid.UUID(record['sessionId'])
        return (record['pid'] == client['pid'] and record.get('kind') == 'interactive'
            and record.get('entrypoint') == 'cli' and started_with(record, client))
    except (KeyError, TypeError, ValueError):
        return False


BACKGROUND_TOOLS = {'Agent': 'agent', 'Task': 'agent', 'Workflow': 'workflow', 'Monitor': 'monitor'}


def launched_id(kind, result, text):
    """The task identifier of a launch that keeps running after its result."""
    result = result if isinstance(result, dict) else {}
    if kind == 'agent':
        if result.get('agentId') and (result.get('isAsync') or result.get('status') == 'async_launched'):
            return result['agentId']
        found = re.search(r'Async agent launched.*?agentId:\s*([\w-]+)', text, re.S)
        return found.group(1) if found else None
    if kind == 'shell':
        found = re.search(r'with ID:\s*([\w-]+)', text)
        return result.get('backgroundTaskId') or (found.group(1) if found else None)
    # A fallback id must look like one ("task b7xwh463x"), never a plain word.
    found = re.search(r'\btask\s+([A-Za-z0-9_-]*\d[A-Za-z0-9_-]*)', text)
    return result.get('taskId') or (found.group(1) if found else None)


def tool_category(name, inputs):
    if name in {'Edit', 'Write', 'MultiEdit', 'NotebookEdit'}:
        return 'Edición de archivos'
    if name in {'Read', 'Glob', 'Grep'}:
        return 'Exploración de archivos'
    if name in {'WebFetch', 'WebSearch'}:
        return 'Investigación'
    if name in {'AskUserQuestion', 'ExitPlanMode'}:
        return 'Esperando intervención'
    return category(inputs.get('command', ''), name)


class ClaudeTrace:
    def __init__(self, path, session_id):
        self.path, self.session_id = Path(path), session_id
        self.offset = 0
        self.discarding = False
        self.activity = Activity()
        self.active = False
        self.failed = False
        self.last_text = ''
        self.title = ''
        self.custom_title = False
        self.tools = {}
        self.touched = {}
        self.launches = {}
        self.skipped = 0
        self.seen = deque(maxlen=512)
        self.activity.background.folder = str(self.path.parent / session_id / 'subagents')

    def event(self, kind, stamp, **payload):
        self.activity.observe({'type': 'event_msg', 'payload': {'type': kind, **payload}}, stamp)

    def finish(self, stamp, failed=False):
        if not self.active:
            return
        self.activity.final = self.last_text
        self.event('task_aborted' if failed or self.failed else 'task_complete', stamp)
        self.active = False

    def observe(self, record):
        if record.get('isSidechain') or record.get('sessionId', record.get('session_id')) != self.session_id:
            return
        if record.get('type') == 'custom-title':
            self.title = safe_preview(record.get('customTitle') or '', 120)
            self.custom_title = bool(self.title)
            return
        if record.get('type') == 'ai-title':
            if not self.custom_title:
                self.title = safe_preview(record.get('aiTitle') or '', 120)
            return
        ident = record.get('uuid')
        if ident and ident in self.seen:
            return
        try:
            stamp = dt.datetime.fromisoformat(record['timestamp'].replace('Z', '+00:00')).astimezone()
        except (KeyError, AttributeError, TypeError, ValueError):
            return
        if ident:
            self.seen.append(ident)
        self.activity.resources.set_cwd(record.get('cwd'))
        kind = record.get('type')
        # Notices are queued the moment a background task ends, and delivered
        # as an attachment while the orchestrator is busy or as a user message.
        if kind == 'queue-operation' and record.get('operation') == 'enqueue':
            self.activity.background.notification(self._text(record.get('content')), stamp)
            return
        if kind == 'attachment':
            attachment = record.get('attachment') if isinstance(record.get('attachment'), dict) else {}
            if attachment.get('type') == 'queued_command':
                self.activity.background.notification(
                    self._text(attachment.get('prompt', attachment.get('content'))), stamp)
            return
        # Every field is untrusted: a format change must never raise here.
        message = record.get('message') if isinstance(record.get('message'), dict) else {}
        content = message.get('content', [])
        blocks = content if isinstance(content, list) else []
        if kind == 'user':
            results = [block for block in blocks if isinstance(block, dict) and block.get('type') == 'tool_result']
            for block in results:
                tool = block.get('tool_use_id') if isinstance(block.get('tool_use_id'), str) else None
                self.background_result(tool, block, record, stamp)
                label = self.tools.pop(tool, 'Uso de herramientas')
                if block.get('is_error'):
                    self.activity.resources.fail(self.touched.get(tool))
                self.touched.pop(tool, None)
                self.activity.add_action(label, stamp, 'error' if block.get('is_error') else 'ok', ident=tool)
                self.activity.phase = 'Revisando resultados'
            if results or record.get('isMeta'):
                return
            text = text_content(content)
            origin = record.get('origin') if isinstance(record.get('origin'), dict) else {}
            if origin.get('kind') == 'task-notification' or text.lstrip().startswith('<task-notification'):
                # A finished background task wakes the orchestrator: a turn
                # starts, but the notice is not the user's objective.
                self.activity.background.notification(text, stamp)
                self.event('task_started', stamp, turn_id=ident)
                self.activity.phase = 'Revisando una tarea en segundo plano'
                self.active, self.failed, self.last_text = True, False, ''
                self.tools.clear()
                self.touched.clear()
                return
            if text.startswith('[Request interrupted by user'):
                self.finish(stamp, failed=True)
                return
            if text:
                self.event('task_started', stamp, turn_id=ident)
                self.event('user_message', stamp, message=text)
                self.active, self.failed, self.last_text = True, False, ''
                self.tools.clear()
                self.touched.clear()
        elif kind == 'assistant':
            if record.get('isApiErrorMessage'):
                self.failed = True
                self.activity.add_action('Error de Claude', stamp, 'error', ident=ident)
            text = safe_preview(text_content(content))
            if text:
                self.last_text = self.activity.progress = text
                self.activity.updated_at = stamp.timestamp()
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if block.get('type') == 'tool_use':
                    inputs = block.get('input') if isinstance(block.get('input'), dict) else {}
                    name = block.get('name') if isinstance(block.get('name'), str) else ''
                    label = tool_category(name, inputs)
                    if len(self.tools) >= 256:
                        self.tools.pop(next(iter(self.tools)))
                    if isinstance(block.get('id'), str):
                        self.tools[block['id']] = label
                    self.background_launch(block, stamp)
                    keys = self.activity.resources.tool(name, inputs, stamp)
                    if keys and isinstance(block.get('id'), str):
                        if len(self.touched) >= 256:
                            self.touched.pop(next(iter(self.touched)))
                        self.touched[block['id']] = keys
                    self.activity.phase = label
                    self.activity.updated_at = stamp.timestamp()
                elif block.get('type') == 'thinking':
                    self.activity.phase = 'Analizando'
            if message.get('stop_reason') in {'end_turn', 'stop_sequence'}:
                self.finish(stamp)
        elif kind == 'system' and record.get('subtype') == 'turn_duration':
            self.finish(stamp)

    @staticmethod
    def _text(value):
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return ' '.join(item.get('text', '') if isinstance(item, dict) else str(item) for item in value)
        return ''

    def background_launch(self, block, stamp):
        name, inputs = block.get('name', ''), block.get('input') or {}
        if not isinstance(inputs, dict):
            return
        if name in BACKGROUND_TOOLS:
            launch = (BACKGROUND_TOOLS[name], inputs.get('description') or inputs.get('name') or '',
                      inputs.get('timeout_ms'))
        elif name == 'Bash' and inputs.get('run_in_background'):
            launch = ('shell', inputs.get('description') or '', None)
        elif name == 'SendMessage' and isinstance(inputs.get('to'), str):
            launch = ('resume', inputs['to'], None)
        elif name in ('TaskStop', 'KillShell', 'KillBash'):
            launch = ('stop', inputs.get('task_id') or inputs.get('shell_id') or '', None)
        else:
            return
        if len(self.launches) >= 256:
            self.launches.pop(next(iter(self.launches)))
        self.launches[block.get('id')] = launch

    def background_result(self, tool, block, record, stamp):
        launch = self.launches.pop(tool, None)
        if not launch or block.get('is_error'):
            return
        kind, detail, timeout = launch
        text = text_content(block.get('content')) if not isinstance(block.get('content'), str) else block['content']
        result = record.get('toolUseResult')
        if kind == 'resume':
            # The message names a short form; the full identifier is a field.
            data = result if isinstance(result, dict) else {}
            if not data:
                try:
                    data = json.loads(text)
                except (ValueError, TypeError):
                    data = {}
            ident = data.get('agentId') if isinstance(data, dict) else None
            found = re.search(r'Resuming agent\s+([\w-]+)', text) if not ident else None
            if found:
                short = found.group(1)
                ident = next((known for known in self.activity.background.names if known.startswith(short)), short)
            if ident:
                self.activity.background.resume(ident, stamp)
        elif kind == 'stop':
            self.activity.background.finish(detail)
        else:
            ident = launched_id(kind, result, text)
            if ident:
                self.activity.background.start(ident, kind, detail, stamp, timeout)

    def read(self):
        if not self.path.exists():
            return
        if self.path.stat().st_size < self.offset:
            self.__init__(self.path, self.session_id)
        # Skip oversized API/context records; never retain their content between polls.
        limit, budget = 2 * 1024 * 1024, 4 * 1024 * 1024
        with self.path.open('rb') as stream:
            stream.seek(self.offset)
            consumed = 0
            while consumed < budget:
                start = stream.tell()
                line = stream.readline(limit + 1)
                if not line:
                    break
                consumed += len(line)
                complete = line.endswith(b'\n')
                if self.discarding or len(line) > limit:
                    self.discarding = not complete
                    self.offset = stream.tell()
                    continue
                if not complete:
                    self.offset = start
                    break
                self.offset = stream.tell()
                try:
                    record = json.loads(line)
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(record, dict):
                    try:
                        self.observe(record)
                    except Exception:
                        # One malformed record is skipped and counted; it never
                        # stops the reader or replays forever after a restart.
                        self.skipped += 1
