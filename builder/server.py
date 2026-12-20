"""Local build console. Run on the build machine, never inside an agent tool."""
import argparse
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sys
import threading
from urllib.parse import urlsplit
import urllib.request
import webbrowser

if not __package__:sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from builder.catalog import ROOT,catalog
from builder.jobs import Jobs

UI=Path(__file__).with_name('ui')
STATIC={'/':('index.html','text/html; charset=utf-8'),'/index.html':('index.html','text/html; charset=utf-8'),
        '/app.js':('app.js','text/javascript; charset=utf-8'),'/styles.css':('styles.css','text/css; charset=utf-8')}


class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*args):pass
    def _headers(self,status,content_type,length):
        self.close_connection=True;self.send_response(status);self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(length));self.send_header('Connection','close')
        self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer');self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; object-src 'none'")
    def _json(self,status,value):
        data=json.dumps(value,ensure_ascii=False).encode('utf-8');self._headers(status,'application/json; charset=utf-8',len(data));self.end_headers();self.wfile.write(data)
    def _guard(self,api=False):
        origin='http://127.0.0.1:%d'%self.server.server_port
        if self.headers.get('Host')!='127.0.0.1:%d'%self.server.server_port or (self.headers.get('Origin') is not None and self.headers['Origin']!=origin):
            self._json(403,{'error':'仅允许从本机构建台访问。'});return False
        if api:
            received=self.headers.get('Authorization','').encode('utf-8')
            if not hmac.compare_digest(received,('Bearer '+self.server.token).encode('utf-8')):
                self._json(401,{'error':'请通过启动入口重新打开构建台。'});return False
        return True
    def do_GET(self):
        path=urlsplit(self.path).path
        if not self._guard(path.startswith('/api/')):return
        if path in STATIC:
            filename,kind=STATIC[path];data=(UI/filename).read_bytes()
            self._headers(200,kind,len(data));self.end_headers();self.wfile.write(data);return
        if path=='/api/status':self._json(200,{'service':'inner-harness-build-console','instance':self.server.instance});return
        if path=='/api/catalog':self._json(200,catalog(self.server.jobs.materials_root));return
        if path=='/api/build/current':self._json(200,self.server.jobs.current());return
        match=re.fullmatch(r'/api/jobs/(BUILD-[0-9]{8}-[0-9]{4})(?:/artifacts/([0-9]+))?',path)
        if match:
            try:
                if match.group(2) is None:self._json(200,self.server.jobs.get(match.group(1)));return
                artifact=self.server.jobs.artifact(match.group(1),int(match.group(2)))
            except (ValueError,OSError):self._json(404,{'error':'当前构建或已校验产物不存在。'});return
            self._headers(200,'application/octet-stream',artifact.stat().st_size)
            self.send_header('Content-Disposition','attachment; filename="'+artifact.name+'"');self.end_headers()
            with artifact.open('rb') as stream:
                while True:
                    block=stream.read(65536)
                    if not block:break
                    self.wfile.write(block)
            return
        self._json(404,{'error':'页面不存在。'})
    def do_POST(self):
        if not self._guard(True):return
        if self.path not in ('/api/build','/api/shutdown'):self._json(404,{'error':'操作不存在。'});return
        try:
            if self.headers.get('Transfer-Encoding') or self.headers.get('Content-Type','').split(';')[0]!='application/json':raise ValueError()
            length=int(self.headers.get('Content-Length','0'))
            if not 0<length<=8192:raise ValueError()
            value=json.loads(self.rfile.read(length).decode('utf-8'))
            if self.path=='/api/shutdown':
                if value!={}:raise ValueError('退出请求不能包含其他参数。')
                self.server.jobs.request_shutdown();self._json(200,{'stopping':True})
                threading.Thread(target=self.server.shutdown,daemon=True).start();return
            if not isinstance(value,dict) or set(value)!={'target','scene','format'}:raise ValueError('仅接受平台、场景与交付格式。')
            job=self.server.jobs.submit(value['target'],value['scene'],value['format'])
        except (ValueError,UnicodeError) as error:self._json(400,{'error':str(error) or '构建选择无效。'});return
        except RuntimeError as error:self._json(409,{'error':str(error)});return
        self._json(202,job)


def make_server(jobs,port=0,token=None):
    server=ThreadingHTTPServer(('127.0.0.1',port),Handler)
    server.jobs=jobs;server.token=token or secrets.token_urlsafe(32);server.instance=secrets.token_hex(16)
    return server


def existing(root):
    path=root/'.session.json'
    if path.is_symlink() or not path.is_file() or path.stat().st_size>4096:return None
    try:
        record=json.loads(path.read_text(encoding='utf-8'))
        if type(record['port']) is not int or not 1<=record['port']<=65535:return None
        if not isinstance(record['token'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{30,128}',record['token']):return None
        base='http://127.0.0.1:%d'%record['port']
        request=urllib.request.Request(base+'/api/status',headers={'Authorization':'Bearer '+record['token']})
        with urllib.request.urlopen(request,timeout=1) as response:value=json.load(response)
        if value.get('service')=='inner-harness-build-console' and value.get('instance')==record['instance']:return base+'/#token='+record['token']
    except (OSError,ValueError,KeyError,TypeError):return None
    return None


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=0);parser.add_argument('--no-browser',action='store_true')
    parser.add_argument('--materials-root', type=Path, default=Path(os.environ.get('FORGE_MATERIALS_ROOT', str(ROOT))),
                        help='Local directory containing frozen build inputs')
    parser.add_argument('--output-root', type=Path, default=ROOT/'artifacts/build-console')
    args=parser.parse_args()
    root=args.output_root.resolve()
    try:jobs=Jobs(root,materials_root=args.materials_root)
    except RuntimeError:
        address=existing(root)
        if address and not args.no_browser:webbrowser.open(address,new=2);return
        raise
    server=None;session=root/'.session.json'
    try:
        server=make_server(jobs,args.port)
        if session.is_symlink():raise ValueError('构建台会话文件不能是链接。')
        session.write_text(json.dumps({'port':server.server_port,'token':server.token,'instance':server.instance}),encoding='utf-8');session.chmod(0o600)
        address='http://127.0.0.1:%d/'%server.server_port
        if sys.stdout:print('离线包构建台：'+address,flush=True)
        if not args.no_browser:webbrowser.open(address+'#token='+server.token,new=2)
        server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        if server:server.server_close()
        jobs.close()
        if session.exists() and not session.is_symlink():session.unlink()


if __name__=='__main__':
    try:main()
    except Exception as error:
        message='构建台未能启动。请检查本机 Python、项目素材和运行权限。\n'+str(error)[:300]
        if os.name=='nt' and not sys.stderr:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,message,'Inner Harness 构建台',0x10)
        else:raise
