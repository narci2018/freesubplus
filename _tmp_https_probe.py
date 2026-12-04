import socket, ssl, urllib.request, sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

IP = '142.250.72.196'
HOST = 'www.gstatic.com'

print('--- TCP 80 ---')
try:
    s = socket.create_connection((IP, 80), timeout=6)
    s.sendall(f'GET /generate_204 HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\n\r\n'.encode())
    print(s.recv(200)[:200])
    s.close()
except Exception as e:
    print('ERR', repr(e))

print('--- TCP 443 TLS ---')
try:
    ctx = ssl.create_default_context()
    with socket.create_connection((IP, 443), timeout=6) as raw:
        with ctx.wrap_socket(raw, server_hostname=HOST) as s:
            print('CIPHER', s.cipher()[0])
            s.sendall(f'GET /generate_204 HTTP/1.1\r\nHost: {HOST}\r\nConnection: close\r\n\r\n'.encode())
            print(s.recv(300)[:300])
except Exception as e:
    print('ERR', repr(e))

print('--- urllib https via pinned host (local DNS override) ---')
try:
    req = urllib.request.Request('https://www.gstatic.com/generate_204')
    # pin DNS by using IP in URL with Host header is awkward; use SSL context check off for probe
    ctx = ssl._create_unverified_context()
    with urllib.request.urlopen(urllib.request.Request(f'https://{IP}/generate_204', headers={'Host': HOST}), timeout=6, context=ctx) as r:
        print('STATUS', r.status, r.read(100))
except Exception as e:
    print('ERR', repr(e))
