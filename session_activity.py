"""Bounded, privacy-conscious summaries of observable session events."""
from collections import deque
import json
import os
import re
import unicodedata
from session_metrics import SessionMetrics
from session_verification import VerificationEvidence
from session_resources import ResourceLog, command_paths, patch_paths


def text_content(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ''
    return ' '.join(item.get('text', '') for item in content
        if isinstance(item, dict) and str(item.get('type', '')).lower() in {'text', 'input_text', 'output_text'}
        and isinstance(item.get('text'), str))


def safe_preview(text, limit=180):
    """Preview prose only; omit credential-bearing messages rather than echo them."""
    text = unicodedata.normalize('NFKC', str(text))
    if re.search(r'(?i)\b(password|passwd|contrase[nñ]a|secret|token|authorization|bearer|api[_ -]?key)\b|(?:^|\s)-p\s+\S+|\b(?:sk-|gh[pousr]_|glpat-)[A-Za-z0-9_-]+|-----BEGIN', text):
        return 'Contenido sensible omitido. Consulta la terminal.'
    text = re.sub(r'```[\s\S]*?(?:```|$)', '[código omitido]', text)
    text = re.sub(r'`[^`\n]+`', '[código]', text)
    text = re.sub(r'!?\[([^\]\n]+)\]\([^\)\n]*\)', r'\1', text)
    text = re.sub(r'(\*\*|__)(.+?)\1', r'\2', text)
    text = re.sub(r'(?m)^\s{0,3}(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+)', '', text)
    text = re.sub(r'https?://\S+', '[enlace]', text)
    text = re.sub(r'\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b', '[correo]', text)
    text = re.sub(r'(["\'])(?:[A-Za-z]:[\\/]|/(?:home|Users|tmp|var)/)[^"\']+\1', '[ruta]', text)
    text = re.sub(r'(?:[A-Za-z]:[\\/]|/(?:home|Users|tmp|var)/)\S+', '[ruta]', text)
    text = re.sub(r'\b[A-Za-z0-9_+/=-]{32,}\b', '[identificador]', text)
    text = ''.join(character for character in text if character.isprintable() or character.isspace())
    text = ' '.join(text.replace('```', '').split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def is_control_request(text):
    text = text.strip()
    return bool(re.match(r'(?i)^(?:<environment_context>|<skill>|# AGENTS\.md|These AGENTS\.md|\$[\w-]+\s*$|/?loop(?:\s+and\s+continue\b|\s+\d+[smhd]\b|\s*$)|(?:continue|contin[uú]a|resume|sigue)(?:\s+(?:for|por|durante)\s+\d+.*)?[.!]?\s*$|(?:ok|yes|si|sí|gracias|thanks)[.!]?\s*$)', text))


def category(command='', tool=''):
    """Return a fixed label, never a fragment of a command or its arguments."""
    name = str(tool).lower()
    source = str(command).lower()
    if 'apply_patch' in name or 'apply_patch' in source:
        return 'Edición de archivos'
    if re.search(r'\b(pytest|unittest)\b|\b(cargo|npm|pnpm|yarn|mvn|gradle)\s+(?:run\s+)?test\b', source):
        return 'Pruebas y validación'
    if re.search(r'\bgit\s+push\b|\bgh\s+(pr|issue|release)\s+(create|merge|edit|close)\b', source):
        return 'Publicación y revisión'
    if re.search(r'\bgit\s+(fetch|pull|merge|rebase)\b', source):
        return 'Sincronización Git'
    if re.search(r'\bgit\s+(status|diff|log|show|branch)\b|\bgh\s+(pr|run)\s+(view|checks|list|watch)\b', source):
        return 'Revisión de cambios'
    if re.search(r'\b(cargo|npm|pnpm|yarn)\s+(?:run\s+)?build\b|\bpy_compile\b|\bmvn\s+package\b', source):
        return 'Compilación'
    if 'web' in name or 'search' in name or 'web__run' in source:
        return 'Investigación'
    if 'view_image' in name or 'image' in name or 'screenshot' in name:
        return 'Inspección visual'
    if re.search(r'\b(get-content|get-childitem|rg|find|cat|ls)\b', source) or 'read' in name:
        return 'Exploración de archivos'
    if re.search(r'(?:^|[._])(?:wait|write_stdin|sleep|wait_agent)$', name) or re.search(r'\btools\.write_stdin\s*\(', source):
        return 'Esperando una herramienta'
    return 'Uso de herramientas'


def time_text(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f'{seconds} s'
    if seconds < 3600:
        return f'{seconds // 60} min {seconds % 60:02d} s'
    return f'{seconds // 3600} h {(seconds % 3600) // 60:02d} min'


BACKGROUND_KINDS = ('agent', 'workflow', 'shell', 'monitor')
BACKGROUND_LIMIT = 64
# A task without a completion notice stops counting after this much silence:
# subagents write their own transcript continuously while they work.
BACKGROUND_STALE = {'agent': 30 * 60, 'workflow': 6 * 3600, 'shell': 6 * 3600, 'monitor': 3600}
TERMINAL_STATUSES = {'completed', 'failed', 'stopped', 'killed', 'error', 'cancelled', 'canceled', 'timeout'}


class BackgroundTasks:
    """Bounded record of delegated work that outlives the turn that started it.

    Holds task identifiers, kinds, sanitized short descriptions and times only.
    """

    def __init__(self):
        self.tasks = {}
        self.names = {}
        self.folder = None

    def start(self, ident, kind, description, stamp, timeout=None):
        if not ident or kind not in BACKGROUND_KINDS:
            return
        ident = str(ident)[:80]
        if ident not in self.tasks and len(self.tasks) >= BACKGROUND_LIMIT:
            del self.tasks[min(self.tasks, key=lambda key: self.tasks[key]['started_at'])]
        description = safe_preview(description or '', 80) or self.names.get(ident, '')
        at = stamp.timestamp()
        self.tasks[ident] = {'kind': kind, 'description': description, 'started_at': at, 'seen_at': at,
                             'timeout': timeout if isinstance(timeout, (int, float)) and timeout > 0 else None}
        if description:
            if ident not in self.names and len(self.names) >= BACKGROUND_LIMIT:
                del self.names[next(iter(self.names))]
            self.names[ident] = description

    def resume(self, ident, stamp):
        self.start(ident, 'agent', self.names.get(str(ident), ''), stamp)

    def finish(self, ident):
        return self.tasks.pop(str(ident), None) is not None

    def touch(self, ident, stamp):
        if str(ident) in self.tasks:
            self.tasks[str(ident)]['seen_at'] = stamp.timestamp()

    def notification(self, text, stamp):
        """Apply a ``<task-notification>``; return True when it was one."""
        if '<task-notification' not in text:
            return False
        # One delivery can batch several notices.
        for block in re.findall(r'<task-notification>(.*?)(?:</task-notification>|$)', text[:400000], re.S):
            ident = re.search(r'<task-id>\s*([\w.:-]{1,80})\s*</task-id>', block)
            status = re.search(r'<status>\s*(\w+)\s*</status>', block)
            if ident:
                if status and status.group(1).lower() in TERMINAL_STATUSES:
                    self.finish(ident.group(1))
                else:
                    self.touch(ident.group(1), stamp)
        return True

    def _activity(self, ident, task):
        latest = task['seen_at']
        if task['kind'] == 'agent' and self.folder:
            try:
                latest = max(latest, os.stat(os.path.join(self.folder, f'agent-{ident}.jsonl')).st_mtime)
            except (OSError, ValueError):
                pass
        return latest

    def summary(self, now=None):
        import time
        now = time.time() if now is None else now
        items = []
        for ident, task in list(self.tasks.items()):
            latest = self._activity(ident, task)
            limit = task['timeout'] / 1000 + 60 if task['kind'] == 'monitor' and task['timeout'] else BACKGROUND_STALE[task['kind']]
            if now - latest > limit:
                continue
            items.append({'kind': task['kind'], 'description': task['description'],
                          'started_at': task['started_at'], 'last_activity': latest})
        if not items:
            return {}
        items.sort(key=lambda item: item['last_activity'], reverse=True)
        counts = {kind: sum(item['kind'] == kind for item in items) for kind in BACKGROUND_KINDS}
        return {'running': len(items), **{kind + 's': count for kind, count in counts.items()},
                'updated_at': items[0]['last_activity'], 'items': items[:6]}


class Activity:
    def __init__(self):
        self.objective = ''
        self.progress = ''
        self.final = ''
        self.phase = 'En espera'
        self.started_at = None
        self.finished_at = None
        self.updated_at = None
        self.actions = deque(maxlen=4)
        self.seen = deque(maxlen=256)
        self.count = 0
        self.turn_id = None
        self.last_completed_at = None
        self.last_error_at = None
        self.last_interrupted_at = None
        self.last_completion_error = False
        self.last_result = ''
        self.metrics = SessionMetrics()
        self.verification = VerificationEvidence()
        self.resources = ResourceLog()
        self.background = BackgroundTasks()

    def add_action(self, label, stamp, outcome='info', ident=None):
        if ident and ident in self.seen:
            return
        if ident:
            self.seen.append(ident)
        self.actions.appendleft({'label': label, 'at': stamp.timestamp(), 'outcome': outcome})
        if outcome == 'error':
            self.last_error_at = max(self.last_error_at or 0, stamp.timestamp())
        self.count += 1
        self.metrics.action(label, outcome, stamp)
        self.verification.observe(label, outcome, stamp)
        self.updated_at = stamp.timestamp()

    def observe(self, record, stamp):
        payload = record.get('payload', {})
        kind = record.get('type')
        event = payload.get('type')
        if kind in ('session_meta', 'turn_context'):
            self.resources.set_cwd(payload.get('cwd'))
        if kind == 'event_msg':
            turn = payload.get('turn_id') or payload.get('task_id')
            if event == 'task_started':
                if turn and turn == self.turn_id:
                    return
                self.metrics.start(stamp, turn)
                self.started_at = stamp.timestamp()
                self.finished_at = None
                self.turn_id = turn
                self.phase = 'Analizando la solicitud'
                self.progress = self.final = ''
                self.actions.clear()
                self.seen.clear()
                self.count = 0
                self.updated_at = stamp.timestamp()
            elif event in {'task_complete', 'task_completed', 'turn_aborted', 'task_aborted', 'task_interrupted', 'turn_cancelled', 'session_end'}:
                if turn and self.turn_id and turn != self.turn_id:
                    return
                self.metrics.finish(stamp, event in {'task_complete', 'task_completed'}, turn)
                self.finished_at = stamp.timestamp()
                self.phase = 'Turno finalizado' if event in {'task_complete', 'task_completed'} else 'Turno interrumpido'
                if self.phase == 'Turno interrumpido':
                    self.last_interrupted_at = max(self.last_interrupted_at or 0, self.finished_at)
                if self.phase == 'Turno finalizado':
                    self.last_completed_at = self.finished_at
                    self.last_completion_error = bool(self.actions and self.actions[0]['outcome'] == 'error')
                    self.last_result = self.final
                self.updated_at = stamp.timestamp()
            elif event == 'user_message':
                message = payload.get('message', '')
                if isinstance(message, str) and not is_control_request(message):
                    self.objective = safe_preview(message)
                    self.updated_at = stamp.timestamp()
            elif event == 'item_completed':
                if turn and self.turn_id and turn != self.turn_id:
                    return
                item = payload.get('item', {})
                if not isinstance(item, dict):
                    return
                item_kind = item.get('type', '')
                if item_kind == 'UserMessage':
                    text = text_content(item.get('content'))
                    if text and not is_control_request(text):
                        self.objective = safe_preview(text)
                        self.updated_at = stamp.timestamp()
                elif item_kind == 'AgentMessage':
                    text = safe_preview(text_content(item.get('content')))
                    if item.get('phase') == 'commentary':
                        self.progress = text
                    elif item.get('phase') == 'final':
                        self.final = text
                        if self.phase == 'Turno finalizado':
                            self.last_result = text
                    self.updated_at = stamp.timestamp()
                elif item_kind in {'CommandExecution', 'FileChange', 'McpToolCall', 'ImageView', 'Extension'}:
                    label = {'FileChange': 'Edición de archivos', 'ImageView': 'Inspección visual'}.get(item_kind)
                    if item_kind == 'Extension':
                        label = category(tool=item.get('kind', ''))
                    label = label or category(item.get('command', ''), item.get('tool', ''))
                    code = item.get('exit_code')
                    result = item.get('result')
                    reported_error = isinstance(result, dict) and result.get('isError') is True
                    failed = reported_error or (code is not None and code != 0) or str(item.get('status', '')).lower() in {'failed', 'error'}
                    outcome = 'error' if failed else 'ok' if code == 0 or str(item.get('status', '')).lower() == 'completed' else 'info'
                    self.observe_resources(item, stamp, outcome)
                    self.add_action(label, stamp, outcome, item.get('id'))
                    self.phase = 'Revisando resultados'
        elif kind == 'response_item':
            if event in {'function_call', 'custom_tool_call'}:
                arguments = payload.get('arguments', payload.get('input', ''))
                try:
                    parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
                except (ValueError, TypeError):
                    parsed = None
                command = parsed.get('cmd', parsed.get('command', '')) if isinstance(parsed, dict) else arguments
                name = payload.get('name', '')
                if name == 'apply_patch':
                    self.resources.paths(patch_paths(parsed.get('input', '') if isinstance(parsed, dict) else arguments,
                                                     self.resources.cwd), stamp)
                elif isinstance(parsed, dict):
                    self.resources.tool(name, parsed, stamp)
                self.phase = category(command, payload.get('name', ''))
                self.updated_at = stamp.timestamp()
            elif event == 'reasoning':
                # Observe only the event type, never reasoning text or summaries.
                self.phase = 'Analizando'
                self.updated_at = stamp.timestamp()

    def observe_resources(self, item, stamp, outcome):
        kind = item.get('type')
        if kind == 'CommandExecution':
            workdir = item.get('cwd') or self.resources.cwd
            pairs = command_paths(item.get('command', ''), workdir)
            for parsed in item.get('parsed_cmd') or []:
                if isinstance(parsed, dict) and parsed.get('type') in ('read', 'list_files', 'search') and parsed.get('path'):
                    path = parsed['path'] if os.path.isabs(str(parsed['path'])) else os.path.join(workdir or '', str(parsed['path']))
                    if os.path.isabs(path):
                        pairs.append((os.path.normpath(path), 'read' if parsed['type'] == 'read' else 'search'))
            self.resources.paths(pairs, stamp, outcome)
        elif kind == 'FileChange' and isinstance(item.get('changes'), (dict, list)):
            changes = item['changes']
            names = changes.keys() if isinstance(changes, dict) else [c.get('path') for c in changes if isinstance(c, dict)]
            base = self.resources.cwd
            self.resources.paths([(os.path.normpath(name if os.path.isabs(name) else os.path.join(base or '', name)), 'write')
                                  for name in names if isinstance(name, str) and (os.path.isabs(name) or base)][:32],
                                 stamp, outcome)
        elif kind == 'McpToolCall' and item.get('server'):
            self.resources.tool('mcp__' + str(item['server']) + '__' + str(item.get('tool', '')), {}, stamp, outcome=outcome)

    def summary(self):
        return {'objective': self.objective, 'progress': self.progress, 'final': self.final,
            'phase': self.phase, 'started_at': self.started_at, 'finished_at': self.finished_at,
            'last_completed_at': self.last_completed_at, 'last_completion_error': self.last_completion_error,
            'last_error_at': self.last_error_at, 'last_interrupted_at': self.last_interrupted_at,
            'last_result': self.last_result, 'stats': self.metrics.summary(),
            'verification': self.verification.summary(),
            'updated_at': self.updated_at, 'action_count': self.count, 'actions': list(self.actions),
            'resources': self.resources.summary(), 'background': self.background.summary()}
