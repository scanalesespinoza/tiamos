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
    """A job stopped in its shell (Ctrl+Z) or a zombie: not a working agent session.

    Claude Code reports a suspended client and the client started next in the
    same terminal as the same session, so listing both shows a duplicate.
    """
    try:
        return process.status() in (psutil.STATUS_STOPPED, psutil.STATUS_ZOMBIE)
    except (psutil.Error, OSError):
        return False  # unknown: keep the session rather than hide a live one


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
