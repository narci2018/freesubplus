import socket, ssl, sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
IP = '142.250.72.196'
for HOST in ('www.gstatic.com', None, 'www.google.com'):
    for attempt in range(2):
        try:
            ctx = ssl.create_default_context()
            with socket.create_connection((IP, 443), timeout=8) as raw:
                with ctx.wrap_socket(raw, server_hostname=HOST) as s:
                    cert = s.getpeercert()
                    print('OK', HOST, 'cipher', s.cipher()[0], 'cert_subject', cert.get('subject') if cert else None)
                    s.sendall(b'GET /generate_204 HTTP/1.1\r\nHost: www.gstatic.com\r\nConnection: close\r\n\r\n')
                    print('RESP', s.recv(200)[:200])
        except Exception as e:
            print('ERR', HOST, repr(e))
