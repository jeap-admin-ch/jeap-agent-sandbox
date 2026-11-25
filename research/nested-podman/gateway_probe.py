#!/usr/bin/env python3
"""Offline gateway fixture: two local destinations, one blocked by its firewall."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import subprocess
import threading


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'GATEWAY_ALLOWED')

    def log_message(self, *args):
        pass


subprocess.run(['iptables', '-A', 'OUTPUT', '-p', 'tcp', '--dport', '18081',
                '-m', 'owner', '--uid-owner', '101', '-j', 'ACCEPT'], check=True)
subprocess.run(['iptables', '-A', 'OUTPUT', '-p', 'tcp', '--dport', '18081', '-j', 'REJECT'], check=True)
for port in (18080, 18081):
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
print('GATEWAY_READY ' + os.readlink('/proc/self/ns/user'), flush=True)
threading.Event().wait()
