"""Current controlling-terminal identity, including newly allocated Linux PTYs."""
import os
from pathlib import Path
import sys


def controlling_terminal(process):
    if sys.platform != 'linux':
        return process.terminal()
    # psutil's Linux terminal() resolves tty_nr through a cached /dev map.
    # A long-running observer must also recognize PTYs created after that map.
    # Read only process metadata; never open the terminal or its contents.
    try:
        stat = Path(f'/proc/{process.pid}/stat').read_text()
        # comm is parenthesized and can itself contain spaces or parentheses.
        device = int(stat.rsplit(')', 1)[1].split()[4])
    except (OSError, ValueError, IndexError):
        return None
    return device or None


def processes_named(names, proc='/proc'):
    """PIDs whose kernel command name is in ``names``, or None off Linux.

    Reading the one-line ``comm`` file of each process is far cheaper than a
    full psutil scan of every process every few seconds; callers inspect only
    the few matches with psutil.
    """
    if sys.platform != 'linux':
        return None
    names = {name.lower() for name in names}
    found = []
    try:
        entries = os.scandir(proc)
    except OSError:
        return None
    with entries:
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                with open(os.path.join(proc, entry.name, 'comm'), 'rb') as stream:
                    name = stream.read(64).strip().decode('utf-8', 'replace').lower()
            except OSError:
                continue
            if name in names:
                found.append(int(entry.name))
    return found


def suspended(process, psutil):
    """A job stopped in its shell (Ctrl+Z) or a zombie.

    ptrace stops (debuggers, strace) are 'tracing-stop' on Linux and are not
    suspended. An unknown status is not suspended: never hide a live session.
    """
    try:
        return process.status() in (psutil.STATUS_STOPPED, psutil.STATUS_ZOMBIE)
    except (psutil.Error, OSError):
        return False


def without_suspended_duplicates(entries, psutil):
    """Values of ``(process, key, value)`` entries, minus suspended duplicates.

    Claude Code reports a client stopped with Ctrl+Z and the client started
    next in the same terminal as the same session, which would show twice. A
    suspended process is dropped only when a live one shares its key (provider
    and terminal); a lone suspended session stays visible.
    """
    entries = list(entries)
    stopped = [suspended(process, psutil) for process, _key, _value in entries]
    live = {key for (process, key, _value), off in zip(entries, stopped) if not off}
    return [value for (process, key, value), off in zip(entries, stopped) if not (off and key in live)]


def candidate_processes(names, psutil):
    """psutil processes possibly named ``names``: a /proc fast path or a full scan."""
    pids = processes_named(names)
    if pids is None:
        return psutil.process_iter(['name'])
    result = []
    for pid in pids:
        try:
            result.append(psutil.Process(pid))
        except psutil.Error:
            continue
    return result
