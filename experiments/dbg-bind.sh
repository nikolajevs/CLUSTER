python - <<'EOF'
import socket
for port in (50052, 50053, 9091, 8080):
    s = socket.socket()
    try:
        s.bind(('127.0.0.1', port)); print(port, 'OK')
    except OSError as e:
        print(port, 'FAIL', e)
    s.close()
EOF
echo ===reserved===
cat /proc/sys/net/ipv4/ip_local_reserved_ports 2>/dev/null
echo ===uid===
id
