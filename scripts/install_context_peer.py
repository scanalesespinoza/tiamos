"""Install tiamos's optional, read-only context-peer integration for the desktop user.

Creates a private virtual environment with context-peer pinned to a reviewed
commit, then installs the operator's onboarding bundle for tiamos's own
observer identity into ~/.config/tiamos/context-peer/ (never another agent's
or the human's configuration). The bundle's SHA-256 must be given and match.
Credentials are installed by context-peer with mode 600 and are never printed.

    python3 scripts/install_context_peer.py --bundle tiamos.cpeer-bundle.tar --bundle-sha256 <hash> --delete-bundle

Restart tiamos afterwards (tiamos off; tiamos on).
"""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tomllib
import venv

# Reviewed context-peer revision: observer role, signed verdicts, both subject formats.
CONTEXT_PEER = 'git+https://github.com/os-santiago/context-peer@82d5ee9505121bf27b61ab16c258f258ce262402'
HOME = Path.home()
VENV = HOME / '.local/share/tiamos/context-peer/venv'
CONFIG_DIR = HOME / '.config/tiamos/context-peer'


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--bundle', required=True, type=Path, help="the operator's tiamos onboarding bundle")
    parser.add_argument('--bundle-sha256', required=True, help='SHA-256 the operator gave you for the bundle')
    parser.add_argument('--package', default=CONTEXT_PEER, help='pinned context-peer requirement')
    parser.add_argument('--force', action='store_true', help='replace files installed from an earlier bundle')
    parser.add_argument('--delete-bundle', action='store_true', help='delete the bundle after a successful install')
    args = parser.parse_args()
    if os.name != 'posix' or os.getuid() == 0:
        parser.error('Run as your desktop user (not root); context-peer clients are POSIX only.')
    if not args.bundle.is_file():
        parser.error(f'Bundle not found: {args.bundle}')
    if sha256(args.bundle) != args.bundle_sha256.strip().lower():
        raise SystemExit('The bundle does not match the SHA-256 you were given; nothing was installed.')
    if not (VENV / 'bin/python').is_file():
        print(f'Creating {VENV}')
        venv.EnvBuilder(with_pip=True, clear=False).create(VENV)
    print('Installing the pinned context-peer client')
    subprocess.run([str(VENV / 'bin/python'), '-m', 'pip', 'install', '--quiet', '--disable-pip-version-check',
                    f'context-peer @ {args.package}'], check=True)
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
    if role != 'observer':
        raise SystemExit('This bundle is not an observer identity. tiamos only uses read-only identities; '
                         f'remove {CONFIG_DIR} and ask the hub operator for an observer bundle.')
    if args.delete_bundle:
        args.bundle.unlink()
        print('Deleted the bundle.')
    print(f'Installed. Configuration: {config}. Restart tiamos (tiamos off; tiamos on).')


if __name__ == '__main__':
    main()
