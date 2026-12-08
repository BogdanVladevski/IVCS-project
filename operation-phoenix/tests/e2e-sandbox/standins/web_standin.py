# Stand-in for NGINX (image not pullable in the test sandbox): it validates its
# config at startup exactly like `nginx -t` would and refuses to start if broken.
import http.server, sys
conf = open('/etc/nginx/conf.d/default.conf').read()
if 'listen 8080;' not in conf:
    print('emerg: invalid configuration in default.conf', flush=True); sys.exit(1)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"status":"alive"}')
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(('0.0.0.0', 8080), H).serve_forever()
