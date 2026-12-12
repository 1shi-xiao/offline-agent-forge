"""Lab-only Win7 response transport probe; no model calls or real credentials.

Run with the candidate Python: python -I app/tests/probe_unauthenticated_post.py
Reports only response status or transport error type for five fresh connections
per body shape. Deliberately preserve the known bodyful POST observation.
"""
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app


def main():
    results = []
    with tempfile.TemporaryDirectory(prefix='inner-auth-probe-') as directory:
        data = Path(directory)
        host = app.FirstRunHost(data, Path(sys.executable))
        server = app.make_app_server(host, 'synthetic-lab-token-not-sent', host.settings, data)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            for shape, body in (('empty', None), ('empty_object', '{}')):
                for trial in range(1, 6):
                    connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
                    result = {'bodyShape': shape, 'trial': trial}
                    try:
                        connection.request('POST', '/v1/setup', body=body,
                                           headers={'Content-Type': 'application/json'})
                        response = connection.getresponse()
                        response.read()
                        result.update(status=response.status, transport='response')
                    except (OSError, http.client.HTTPException) as error:
                        result.update(status=None, transport=type(error).__name__)
                        if getattr(error, 'winerror', None) is not None:
                            result['winerror'] = error.winerror
                    finally:
                        connection.close()
                    results.append(result)
        finally:
            server.shutdown()
            server.server_close()
            worker.join()
            host.close()
    print(json.dumps({'results': results}, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
