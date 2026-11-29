python - <<'EOF'
import socket
for port in (50000, 50100, 51000, 9100, 8090, 9095):
    s = socket.socket()
    try:
        s.bind(('0.0.0.0', port)); print(port, 'OK')
    except OSError as e:
        print(port, 'FAIL', e.errno)
    s.close()
EOF
