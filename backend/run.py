"""CPython 3.8 stdlib CLI. Use python -I backend/run.py serve --config ..."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from inner_harness.http_server import make_server
from inner_harness.service import AgentService


def load_token(path):
    path = Path(path).absolute()
    if path.is_symlink():
        raise ValueError('Token file must not be a symlink')
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        if not path.is_file() or path.stat().st_size > 256:
            raise ValueError('Invalid persisted token')
        token = path.read_text(encoding='ascii').strip()
        if not re.fullmatch(r'[A-Za-z0-9_-]{40,128}', token):
            raise ValueError('Invalid persisted token')
        return token
    token = secrets.token_urlsafe(32)
    with os.fdopen(descriptor, 'w', encoding='ascii') as stream:
        stream.write(token + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    return token


def load_config(path):
    path = Path(path).resolve()
    if path.stat().st_size > 65536:
        raise ValueError('Configuration exceeds size limit')
    config = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(config, dict):
        raise ValueError('Configuration must be a JSON object')
    if 'allow_code_execution' in config and not isinstance(config['allow_code_execution'], bool):
        raise ValueError('allow_code_execution must be a JSON boolean')
    # Explicit opt-in only. Never inherit consent from a command-line flag.
    config.setdefault('allow_code_execution', False)
    if config['allow_code_execution']:
        runtime = config.get('python', {})
        if not isinstance(runtime, dict) or not isinstance(runtime.get('executable'), str):
            raise ValueError('Enabled code execution requires a configured interpreter')
        executable = Path(runtime['executable'])
        if not executable.is_absolute():
            executable = path.parent / executable
        runtime['executable'] = str(executable.resolve())
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    serve = commands.add_parser('serve', help='Start authenticated loopback HTTP API')
    serve.add_argument('--config', type=Path, required=True)
    serve.add_argument('--storage', type=Path, default=Path(__file__).resolve().parents[1] / 'research/.local/independent-backend-data')
    serve.add_argument('--port', type=int, default=8765)
    serve.add_argument('--token-file', type=Path, help='Local private token file; never commit it')
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error('port must be between 0 and 65535')
    service = server = None
    try:
        config = load_config(args.config)
        token_path = args.token_file or args.storage / '.private/backend-token'
        token = load_token(token_path)
        service = AgentService(config, args.storage)
        server = make_server(service, token, args.port)
        print(json.dumps({'url': 'http://127.0.0.1:%d' % server.server_port,
                          'storage': str(args.storage.resolve()),
                          'codeExecutionEnabled': service.allow_code,
                          'authentication': 'Bearer credential stored in the private token file'}, ensure_ascii=True), flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    except Exception:
        # Exception text can contain config URLs or authentication values.
        print('Backend startup or runtime failed; check local configuration and permissions.', file=sys.stderr)
        return 1
    finally:
        if server:
            server.server_close()
        if service:
            service.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
