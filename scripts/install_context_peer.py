"""Install tiamos's optional, read-only context-peer integration for the desktop user.

Creates a private virtual environment with context-peer pinned to a reviewed
commit, then installs the operator's onboarding bundle for tiamos's own
observer identity into ~/.config/tiamos/context-peer/ (never another agent's
or the human's configuration). The bundle's SHA-256 must be given and match.
Credentials are installed by context-peer with mode 600 and are never printed.

    python3 scripts/install_context_peer.py --bundle tiamos.cpeer-bundle.tar --bundle-sha256 <hash> --delete-bundle
    python3 scripts/install_context_peer.py --upgrade-client   # only update the pinned client

Restart tiamos afterwards (tiamos off; tiamos on).

On Windows, run this inside WSL2 (context-peer needs POSIX permissions for its
credentials). It also copies the read-only reader into the WSL home and writes
a marker with the distribution name on the Windows side, which tells tiamos.exe
to read the hub through WSL2. The marker holds no secrets.
"""
import argparse
import hashlib
import os
from pathlib import Path
import json
import shutil
import subprocess
import sys
import tarfile
import tomllib
import venv

# Reviewed context-peer revision: observer role, signed verdicts, both subject formats, and the
# extended presence of #30 (resting/account/working fields), which older readers reject as malformed.
CONTEXT_PEER = 'git+https://github.com/os-santiago/context-peer@77dc62f932e6b76704138830cc423a7679864a48'
HOME = Path.home()
VENV = HOME / '.local/share/tiamos/context-peer/venv'
CONFIG_DIR = HOME / '.config/tiamos/context-peer'


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def bundle_role(path):
    """The role in the bundle's manifest (the only member read; it holds no secrets)."""
    try:
        with tarfile.open(path, 'r') as tar:
            member = tar.getmember('manifest.json')
            if not member.isfile() or member.size > 64 * 1024:
                return None
            manifest = json.loads(tar.extractfile(member).read().decode('utf-8'))
    except (OSError, KeyError, ValueError, tarfile.TarError, AttributeError):
        return None
    return manifest.get('role') if isinstance(manifest, dict) else None


def pinned_commit(package):
    """The commit a git+https requirement pins, or None."""
    _, _, ref = package.rpartition('@')
    return ref if len(ref) == 40 and all(c in '0123456789abcdef' for c in ref) else None


def installed_commit():
    """The commit pip recorded for the installed context-peer (PEP 610 direct_url.json), or None."""
    script = ("import importlib.metadata as m, json\n"
              "info = json.loads(m.distribution('context-peer').read_text('direct_url.json') or '{}')\n"
              "print(info.get('vcs_info', {}).get('commit_id', ''))")
    result = subprocess.run([str(VENV / 'bin/python'), '-I', '-c', script], capture_output=True, text=True)
    return result.stdout.strip() or None if result.returncode == 0 else None


def install_bridge():
    """A copy of the read-only reader next to the client (tiamos on Windows runs it inside WSL2)."""
    source = Path(__file__).resolve().parent.parent / 'context_peer_bridge.py'
    if not source.is_file():
        print(f'warning: {source} not found; run this script from a tiamos checkout to install the reader.')
        return
    target = VENV.parent / 'context_peer_bridge.py'
    shutil.copyfile(source, target)
    os.chmod(target, 0o644)


def in_wsl():
    try:
        return 'microsoft' in Path('/proc/version').read_text().lower()
    except OSError:
        return False


def windows_home():
    """The Windows user profile as a WSL path, or None outside WSL (or without interop).

    PowerShell is asked for UTF-8 explicitly: cmd.exe prints in the OEM code page,
    which garbles names such as C:\\Users\\Sebastián.
    """
    if not in_wsl():
        return None
    script = '[Console]::OutputEncoding = [Text.Encoding]::UTF8; [Console]::Write($env:USERPROFILE)'
    try:
        drive = subprocess.run(['wslpath', '-u', 'C:\\'], capture_output=True, text=True, timeout=10).stdout.strip()
        cwd = drive if drive and Path(drive).is_dir() else None  # avoids the UNC working-directory warning
        output = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                                capture_output=True, timeout=30, cwd=cwd).stdout
        profile = output.decode('utf-8', errors='strict').strip().lstrip('\ufeff')
        if not profile or '%' in profile:
            return None
        path = subprocess.run(['wslpath', '-u', profile], capture_output=True, text=True,
                              encoding='utf-8', timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return Path(path) if path and Path(path).is_dir() else None


def write_windows_marker():
    """Tell tiamos.exe which WSL distribution holds its observer (no secrets: a name only)."""
    home = windows_home()
    distro = os.environ.get('WSL_DISTRO_NAME', '')
    if home is None:
        return None
    marker = home / '.config/tiamos/context-peer/wsl.json'
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({'version': 1, 'distro': distro}) + '\n', encoding='utf-8')
    return marker


def install_client(package):
    print('Installing the pinned context-peer client')
    pip = [str(VENV / 'bin/python'), '-m', 'pip', 'install', '--quiet', '--disable-pip-version-check']
    # The package version does not change between commits, so pip would keep an older
    # commit: force the pinned one, then resolve dependencies normally.
    subprocess.run(pip + ['--force-reinstall', '--no-deps', f'context-peer @ {package}'], check=True)
    subprocess.run(pip + [f'context-peer @ {package}'], check=True)
    expected, found = pinned_commit(package), installed_commit()
    if expected and found != expected:
        raise SystemExit(f'The installed client is at {found or "an unknown revision"}, not the pinned {expected}.')


def announce_windows():
    """Best effort: a failure here never aborts an install that already succeeded."""
    try:
        marker = write_windows_marker()
    except (OSError, ValueError) as error:
        marker, problem = None, type(error).__name__
    else:
        problem = 'Windows interop or the Windows profile was not available'
    if marker is not None:
        print(f'WSL2: tiamos on Windows will read the hub through this distribution (marker: {marker}).')
    elif in_wsl():
        distro = os.environ.get('WSL_DISTRO_NAME', '')
        print(f'warning: could not write the Windows marker ({problem}). Create it by hand on Windows as '
              f'%USERPROFILE%\\.config\\tiamos\\context-peer\\wsl.json with: '
              f'{json.dumps({"version": 1, "distro": distro})}')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--bundle', type=Path, help="the operator's tiamos onboarding bundle")
    parser.add_argument('--bundle-sha256', help='SHA-256 the operator gave you for the bundle')
    parser.add_argument('--upgrade-client', action='store_true',
                        help='only reinstall the pinned client in the existing environment; the identity is untouched')
    parser.add_argument('--package', default=CONTEXT_PEER, help='pinned context-peer requirement')
    parser.add_argument('--force', action='store_true', help='replace files installed from an earlier bundle')
    parser.add_argument('--delete-bundle', action='store_true', help='delete the bundle after a successful install')
    args = parser.parse_args()
    if os.name != 'posix' or os.getuid() == 0:
        parser.error('Run as your desktop user (not root); context-peer clients are POSIX only.')
    if args.upgrade_client:
        if args.bundle or args.bundle_sha256 or args.force or args.delete_bundle:
            parser.error('--upgrade-client only updates the client; it takes no bundle options.')
        if not (VENV / 'bin/python').is_file() or not (CONFIG_DIR / 'config.toml').is_file():
            raise SystemExit('No existing installation to upgrade; install with --bundle first.')
        install_client(args.package)
        install_bridge()
        announce_windows()
        print('Client upgraded. Restart tiamos (tiamos off; tiamos on).')
        return
    if not args.bundle or not args.bundle_sha256:
        parser.error('--bundle and --bundle-sha256 are required (or use --upgrade-client).')
    if not args.bundle.is_file():
        parser.error(f'Bundle not found: {args.bundle}')
    if sha256(args.bundle) != args.bundle_sha256.strip().lower():
        raise SystemExit('The bundle does not match the SHA-256 you were given; nothing was installed.')
    if bundle_role(args.bundle) != 'observer':
        # Checked before anything is installed: a writer bundle would put a signing key on disk.
        raise SystemExit('This is not an observer bundle. tiamos only uses read-only identities; '
                         'nothing was installed. Ask the hub operator for a tiamos observer bundle.')
    if not (VENV / 'bin/python').is_file():
        print(f'Creating {VENV}')
        venv.EnvBuilder(with_pip=True, clear=False).create(VENV)
    install_client(args.package)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(CONFIG_DIR, 0o700)
    config = CONFIG_DIR / 'config.toml'
    env = {key: value for key, value in os.environ.items() if not key.startswith('CPEER_')}
    env['CPEER_STATE_DIR'] = str(CONFIG_DIR / 'state')
    command = [str(VENV / 'bin/cpeer'), '--config', str(config), 'init', '--bundle', str(args.bundle),
               '--bundle-sha256', args.bundle_sha256.strip().lower()]
    if args.force:
        command.append('--force')
    # cpeer prints the resulting settings (paths only) and checks the connection.
    result = subprocess.run(command, env=env)
    if result.returncode:
        raise SystemExit('cpeer init failed; see its message above. Nothing else was changed.')
    with open(config, 'rb') as stream:
        role = tomllib.load(stream).get('role')
    if role != 'observer':  # defence in depth: the manifest check above already refused writers
        raise SystemExit(f'Unexpected role in {config}; remove {CONFIG_DIR} and ask for an observer bundle.')
    install_bridge()
    announce_windows()
    if args.delete_bundle:
        args.bundle.unlink()
        print('Deleted the bundle.')
    print(f'Installed. Configuration: {config}. Restart tiamos (tiamos off; tiamos on).')


if __name__ == '__main__':
    main()
