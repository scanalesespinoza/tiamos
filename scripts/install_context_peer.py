"""Install tiamos's optional, read-only context-peer integration for the desktop user.

Creates a private virtual environment with context-peer pinned to a reviewed
commit, then installs the operator's onboarding bundle for tiamos's own
observer identity into ~/.config/tiamos/context-peer/ (never another agent's
or the human's configuration). The bundle's SHA-256 must be given and match.
Credentials are installed by context-peer with mode 600 and are never printed.

    python3 scripts/install_context_peer.py --bundle tiamos.cpeer-bundle.tar --bundle-sha256 <hash> --delete-bundle
    python3 scripts/install_context_peer.py --upgrade-client   # only update the pinned client

Restart tiamos afterwards (tiamos off; tiamos on).
"""
import argparse
import hashlib
import os
from pathlib import Path
import json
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


def install_client(package):
    print('Installing the pinned context-peer client')
    subprocess.run([str(VENV / 'bin/python'), '-m', 'pip', 'install', '--quiet', '--disable-pip-version-check',
                    f'context-peer @ {package}'], check=True)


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
        if not (VENV / 'bin/python').is_file() or not (CONFIG_DIR / 'config.toml').is_file():
            raise SystemExit('No existing installation to upgrade; install with --bundle first.')
        install_client(args.package)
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
    if args.delete_bundle:
        args.bundle.unlink()
        print('Deleted the bundle.')
    print(f'Installed. Configuration: {config}. Restart tiamos (tiamos off; tiamos on).')


if __name__ == '__main__':
    main()
