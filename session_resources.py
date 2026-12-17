"""Bounded, in-memory record of the resources a session's tools touched.

Only resource identities are kept: file and directory paths, web hosts and MCP
servers, with access counts and times. Never file contents, command output or
full command lines. Shared by both trace readers, so it imports only the
standard library. The summary is never persisted by the desktop app and is
excluded from elevated sessions.
"""
import os
import re
import shlex
from urllib.parse import urlsplit

LIMIT = 240
SUMMARY = 120
PATHS_PER_COMMAND = 8
ACCESSES = ('read', 'write', 'search', 'run')
SENSITIVE = re.compile(r'(?i)(^|[._-])(env|secrets?|credentials?|token|passwd|shadow|netrc|id_rsa|id_ed25519)'
                       r'([._-]|$)|\.(pem|key|p12|pfx|kdbx)$')
EDIT_TOOLS = {'Edit', 'Write', 'MultiEdit', 'NotebookEdit'}
READ_TOOLS = {'Read', 'NotebookRead', 'view_image', 'View'}
SEARCH_TOOLS = {'Glob', 'Grep', 'LS'}
SHELL_TOOLS = {'shell', 'exec_command', 'local_shell', 'container.exec', 'Bash', 'shell_command'}
WRITE_COMMANDS = {'rm', 'mv', 'cp', 'mkdir', 'touch', 'tee', 'chmod', 'chown', 'ln', 'rmdir', 'install', 'truncate'}
SEARCH_COMMANDS = {'rg', 'grep', 'find', 'fd', 'ls', 'tree', 'du', 'git'}
RUN_COMMANDS = {'pytest', 'python', 'python3', 'node', 'npm', 'pnpm', 'yarn', 'bash', 'sh', 'make', 'cargo', 'go',
                'mvn', 'gradle', 'ruby', 'deno', 'bun', 'npx'}
PATCH_HEADER = re.compile(r'^\*\*\* (Add|Update|Delete) File: (.+)$|^\*\*\* Move to: (.+)$', re.M)
FILE_LIKE = re.compile(r'^[\w@~.+-][\w@~.+/-]*\.[A-Za-z0-9]{1,8}$')


def sensitive(path):
    return bool(SENSITIVE.search(os.path.basename(path.rstrip('/'))))


def _absolute(path, base):
    path = os.path.expanduser(str(path).strip().strip('"\''))
    if not path or '\x00' in path or len(path) > 1024:
        return None
    if not os.path.isabs(path):
        if not base or not os.path.isabs(base):
            return None
        path = os.path.join(base, path)
    return os.path.normpath(path)


def command_paths(command, base, check=os.path.exists):
    """Return ``[(path, access)]`` named by a shell command, without its text.

    A token counts as a path only when it exists relative to the command's
    working directory, so patterns and literal arguments are not invented as
    files. Redirections and file-changing commands count as writes.
    """
    if isinstance(command, list):
        tokens = [str(token) for token in command]
        if len(tokens) >= 3 and os.path.basename(tokens[0]) in ('bash', 'sh', 'zsh') and tokens[1] in ('-lc', '-c'):
            return command_paths(tokens[2], base, check)
    else:
        try:
            tokens = shlex.split(str(command), posix=True)
        except ValueError:
            tokens = str(command).split()
    found = []
    seen = set()
    verb = ''
    redirect = False
    checks = 0
    for token in tokens[:400]:
        if token in ('|', '||', '&&', ';', '&'):
            verb, redirect = '', False
            continue
        if token in ('>', '>>', '1>', '2>', '&>'):
            redirect = True
            continue
        if token.startswith(('>', '>>')) and len(token) > 2 and not token.startswith('>&'):
            token, redirect = token.lstrip('>'), True
        if not verb and '=' not in token:
            verb = os.path.basename(token)
            if verb in ('sudo', 'env', 'time', 'nohup', 'timeout'):
                verb = ''
            continue
        if token.startswith('-') or '://' in token or token in ('.', '..'):
            redirect = False
            continue
        bare = '/' not in token and not FILE_LIKE.match(token)
        if bare and not (redirect or re.fullmatch(r'[\w.-]{2,64}', token)):
            redirect = False
            continue
        checks += 1
        if checks > 64:
            break
        path = _absolute(token, base)
        # Bare words (``src``) count only when they exist, like every other path.
        if path and path not in seen and ((redirect and not bare) or check(path)):
            seen.add(path)
            access = ('write' if redirect or verb in WRITE_COMMANDS else 'search' if verb in SEARCH_COMMANDS
                      else 'run' if verb in RUN_COMMANDS else 'read')
            found.append((path, access))
            if len(found) >= PATHS_PER_COMMAND:
                break
        redirect = False
    return found


def patch_paths(text, base):
    found = []
    for match in PATCH_HEADER.finditer(str(text)[:200000]):
        path = _absolute(match.group(2) or match.group(3), base)
        if path:
            found.append((path, 'write'))
    return found[:PATHS_PER_COMMAND * 4]


class ResourceLog:
    def __init__(self, limit=LIMIT):
        self.limit = limit
        self.items = {}
        self.cwd = None

    def set_cwd(self, cwd):
        if isinstance(cwd, str) and os.path.isabs(cwd):
            self.cwd = os.path.normpath(cwd)

    def touch(self, key, access, stamp, outcome='ok', kind='file'):
        if access not in ACCESSES or not key:
            return None
        at = stamp.timestamp() if hasattr(stamp, 'timestamp') else float(stamp)
        item = self.items.get(key)
        if item is None:
            if len(self.items) >= self.limit:
                # Forget the least recently touched resource, not the oldest name.
                del self.items[min(self.items, key=lambda name: self.items[name]['last_at'])]
            item = self.items[key] = {'path': key, 'kind': kind, 'first_at': at, 'last_at': at, 'errors': 0,
                                      'last_access': access, 'sensitive': kind == 'file' and sensitive(key),
                                      **dict.fromkeys(ACCESSES, 0)}
        elif access == item['last_access'] and 0 <= at - item['last_at'] < 2:
            # The same call is often reported both when it starts and when it ends.
            if outcome == 'error':
                item['errors'] += 1
            return item
        item[access] += 1
        item['errors'] += int(outcome == 'error')
        if at >= item['last_at']:
            item['last_at'], item['last_access'] = at, access
        return item

    def paths(self, pairs, stamp, outcome='ok'):
        touched = []
        for path, access in pairs:
            if self.touch(path, access, stamp, outcome):
                touched.append(path)
        return touched

    def fail(self, keys):
        for key in keys or ():
            if key in self.items:
                self.items[key]['errors'] += 1

    def url(self, value, stamp, outcome='ok'):
        try:
            host = urlsplit(str(value)).hostname
        except ValueError:
            host = None
        key = 'web:' + host.lower()[:120] if host else None
        return [key] if key and self.touch(key, 'read', stamp, outcome, kind='web') else []

    def tool(self, name, inputs, stamp, cwd=None, outcome='ok'):
        """Record a Claude-style tool call and return the touched keys."""
        inputs = inputs if isinstance(inputs, dict) else {}
        base = cwd or self.cwd
        if name in EDIT_TOOLS or name in READ_TOOLS:
            path = _absolute(inputs.get('file_path') or inputs.get('notebook_path') or inputs.get('path') or '', base)
            return self.paths([(path, 'write' if name in EDIT_TOOLS else 'read')] if path else [], stamp, outcome)
        if name in SEARCH_TOOLS:
            path = _absolute(inputs.get('path') or base or '', base)
            return self.paths([(path, 'search')] if path else [], stamp, outcome)
        if name in SHELL_TOOLS:
            command = inputs.get('command', inputs.get('cmd', ''))
            workdir = inputs.get('workdir') or inputs.get('cwd') or base
            return self.paths(command_paths(command, workdir), stamp, outcome)
        if name == 'apply_patch':
            return self.paths(patch_paths(inputs.get('input', ''), base), stamp, outcome)
        if name == 'WebFetch':
            return self.url(inputs.get('url', ''), stamp, outcome)
        if name.startswith('mcp__'):
            server = name.split('__')[1][:60] if name.count('__') >= 2 else ''
            return [key] if server and self.touch(key := 'mcp:' + server, 'run', stamp, outcome, kind='mcp') else []
        return []

    def summary(self, limit=SUMMARY):
        newest = sorted(self.items.values(), key=lambda item: item['last_at'], reverse=True)[:limit]
        return [dict(item) for item in newest]
