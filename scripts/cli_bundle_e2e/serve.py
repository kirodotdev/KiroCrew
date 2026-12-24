"""The download host inside the container: serves /cdn over TLS and logs every path."""

import http.server
import os
import ssl


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args):
        super().__init__(*args, directory="/cdn")

    def log_message(self, fmt, *args):
        with open("/tmp/requests", "a") as log:
            log.write(self.path + " " + str(args[1] if len(args) > 1 else "") + "\n")


server = http.server.ThreadingHTTPServer(("127.0.0.1", 443), Handler)
context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.load_cert_chain("/t/tls.pem", "/t/tls.key")
server.socket = context.wrap_socket(server.socket, server_side=True)
os.close(os.open("/tmp/ready", os.O_CREAT))
server.serve_forever()
