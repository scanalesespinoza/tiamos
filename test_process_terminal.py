import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import psutil

from process_terminal import controlling_terminal


class TerminalIdentityTests(unittest.TestCase):
    def test_linux_stat_handles_parentheses_and_disappearing_processes(self):
        process = SimpleNamespace(pid=42)
        with patch('process_terminal.sys.platform', 'linux'):
            for text, expected in [('42 (a ) b) S 1 2 3 34818 0', 34818),
                                   ('42 (server) S 1 2 3 0 0', None), ('invalid', None)]:
                with self.subTest(text=text), patch.object(Path, 'read_text', return_value=text):
                    self.assertEqual(controlling_terminal(process), expected)
            with patch.object(Path, 'read_text', side_effect=FileNotFoundError):
                self.assertIsNone(controlling_terminal(process))

    def test_other_platforms_keep_native_terminal_lookup(self):
        with patch('process_terminal.sys.platform', 'darwin'):
            self.assertEqual(controlling_terminal(SimpleNamespace(terminal=lambda: '/dev/ttys001')),
                             '/dev/ttys001')

    @unittest.skipUnless(sys.platform == 'linux', 'Live Linux PTY regression')
    def test_both_discoverers_observe_tabs_opened_after_the_first_scan(self):
        import pty
        from elevated_sessions import collect
        from portable_discovery import native_clients

        # Prime psutil before allocating new terminal devices, just as the
        # long-running monitor does before the user opens additional tabs.
        psutil.Process().terminal()
        processes, fds, clients = [], [], []
        terminal = SimpleNamespace(pid=os.getpid(), name=lambda: 'kitty',
                                   uids=lambda: SimpleNamespace(real=1000), create_time=lambda: 1)
        try:
            for index in range(3):
                master, slave = pty.openpty()
                fds.extend((master, slave))
                child = subprocess.Popen([sys.executable, '-c',
                    'import os, fcntl, termios, time; os.setsid(); '
                    'fcntl.ioctl(0, termios.TIOCSCTTY, 0); time.sleep(30)'],
                    stdin=slave, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                processes.append(child)
                process = psutil.Process(child.pid)
                deadline = time.monotonic() + 5
                while controlling_terminal(process) is None and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertEqual(controlling_terminal(process), os.fstat(slave).st_rdev)
                # Only provider and ancestry are synthetic; terminal identity
                # comes from the real child and newly allocated kernel PTY.
                clients.append(SimpleNamespace(pid=child.pid, info={'name': 'codex'},
                    name=lambda: 'codex', status=lambda: 'sleeping', uids=lambda: SimpleNamespace(real=0),
                    parents=lambda: [terminal], create_time=process.create_time,
                    cwd=lambda: '/test', open_files=lambda: []))
                self.assertEqual(len(collect(1000, clients)['sessions']), index + 1)
                with patch('portable_discovery.os.getuid', return_value=0), \
                     patch('portable_discovery.candidate_processes', return_value=clients):
                    self.assertEqual(len(native_clients()), index + 1)
            # No controlling terminal means no avatar, even with valid ancestry.
            background = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],
                start_new_session=True, stdin=subprocess.DEVNULL)
            processes.append(background)
            clients[0].pid = background.pid
            self.assertEqual(len(collect(1000, clients)['sessions']), 2)
        finally:
            for child in processes:
                child.terminate()
                child.wait(timeout=5)
            for fd in fds:
                os.close(fd)


if __name__ == '__main__':
    unittest.main()


class ProcessesNamedTests(unittest.TestCase):
    def test_reads_comm_files_and_skips_vanished_processes(self):
        import os, sys, tempfile
        from unittest.mock import patch
        from process_terminal import processes_named
        with tempfile.TemporaryDirectory() as proc:
            for pid, name in ((10, 'claude\n'), (11, 'bash\n'), (12, 'Codex\n')):
                os.makedirs(os.path.join(proc, str(pid)))
                with open(os.path.join(proc, str(pid), 'comm'), 'w') as stream:
                    stream.write(name)
            os.makedirs(os.path.join(proc, '13'))  # exited between listing and reading
            os.makedirs(os.path.join(proc, 'self'))
            with patch.object(sys, 'platform', 'linux'):
                self.assertEqual(sorted(processes_named(('claude', 'codex'), proc)), [10, 12])
            with patch.object(sys, 'platform', 'darwin'):
                self.assertIsNone(processes_named(('claude',), proc))


class SuspendedTests(unittest.TestCase):
    def test_stopped_and_zombie_jobs_are_suspended_unknown_is_not(self):
        from process_terminal import suspended
        state = lambda value: SimpleNamespace(status=lambda: value)
        self.assertTrue(suspended(state(psutil.STATUS_STOPPED), psutil))
        self.assertTrue(suspended(state(psutil.STATUS_ZOMBIE), psutil))
        self.assertFalse(suspended(state(psutil.STATUS_SLEEPING), psutil))
        self.assertFalse(suspended(state(psutil.STATUS_TRACING_STOP), psutil), 'A debugger stop is not Ctrl+Z')
        def gone():
            raise psutil.NoSuchProcess(1)
        self.assertFalse(suspended(SimpleNamespace(status=gone), psutil))
        def denied():
            raise psutil.AccessDenied(1)
        self.assertFalse(suspended(SimpleNamespace(status=denied), psutil))

    def test_only_duplicates_are_dropped(self):
        from process_terminal import without_suspended_duplicates
        state = lambda value: SimpleNamespace(status=lambda: value)
        entries = [(state('stopped'), 'tab1', 'old'), (state('sleeping'), 'tab1', 'new'),
                   (state('stopped'), 'tab2', 'lone'), (state('running'), 'tab3', 'a'), (state('running'), 'tab3', 'b')]
        self.assertEqual(without_suspended_duplicates(entries, psutil), ['new', 'lone', 'a', 'b'])

    @unittest.skipUnless(os.name == 'posix', 'job control is POSIX')
    def test_a_real_stopped_process(self):
        import signal
        from process_terminal import suspended
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        process = psutil.Process(child.pid)
        self.assertFalse(suspended(process, psutil))
        os.kill(child.pid, signal.SIGSTOP)
        for _ in range(100):
            if process.status() == psutil.STATUS_STOPPED:
                break
            time.sleep(.02)
        self.assertTrue(suspended(process, psutil))
        os.kill(child.pid, signal.SIGCONT)


@unittest.skipUnless(os.name == 'posix', 'POSIX discovery')
class PortableSuspendedTests(unittest.TestCase):
    def test_user_discovery_hides_only_a_suspended_duplicate(self):
        from portable_discovery import native_clients
        def client(pid, tty, status):
            return SimpleNamespace(pid=pid, name=lambda: 'claude', status=lambda: status,
                                   uids=lambda: SimpleNamespace(real=1000), tty=tty, parents=lambda: [],
                                   create_time=lambda: pid, cwd=lambda: '/work', open_files=lambda: [])
        clients = [client(1, 'pts/1', 'stopped'), client(2, 'pts/1', 'sleeping'), client(3, 'pts/2', 'stopped')]
        with patch('portable_discovery.os.getuid', return_value=1000), \
             patch('portable_discovery.candidate_processes', return_value=clients), \
             patch('portable_discovery.controlling_terminal', side_effect=lambda p: p.tty):
            self.assertEqual(sorted(row['pid'] for row in native_clients()), [2, 3])
