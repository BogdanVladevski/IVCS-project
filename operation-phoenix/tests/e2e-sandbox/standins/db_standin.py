# Stand-in for PostgreSQL: a TCP listener on 5432 (the responder probes TCP).
import socket
s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('0.0.0.0', 5432)); s.listen()
while True:
    c, _ = s.accept(); c.close()
