import socket
import ssl
import time

# SOCKS5 handshake
def test_socks_google(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(15)
    print(f"Connecting to SOCKS5 127.0.0.1:{port}...")
    s.connect(('127.0.0.1', port))
    
    # Auth
    s.sendall(b'\x05\x01\x00')
    auth_resp = s.recv(2)
    print("Auth response:", auth_resp)
    if auth_resp != b'\x05\x00':
        print("Auth failed!")
        return
    
    # Connect to www.google.com:443 (domain 0x03)
    domain = b"www.google.com"
    req = b'\x05\x01\x00\x03' + bytes([len(domain)]) + domain + (443).to_bytes(2, 'big')
    print("Sending SOCKS5 CONNECT www.google.com:443...")
    t0 = time.time()
    s.sendall(req)
    conn_resp = s.recv(10)
    print(f"CONNECT response ({time.time()-t0:.2f}s):", conn_resp)
    if not conn_resp or conn_resp[1] != 0:
        print("CONNECT failed! Error code:", conn_resp[1] if conn_resp else "None")
        return
    
    # Now wrap with TLS
    print("Starting TLS handshake with www.google.com...")
    ctx = ssl.create_default_context()
    tls_sock = ctx.wrap_socket(s, server_hostname="www.google.com")
    t0 = time.time()
    tls_sock.do_handshake()
    print(f"TLS handshake SUCCESS ({time.time()-t0:.2f}s)! Cipher:", tls_sock.cipher())
    
    # Send HTTP GET
    http_req = b"GET / HTTP/1.1\r\nHost: www.google.com\r\nUser-Agent: Mozilla/5.0\r\nConnection: close\r\n\r\n"
    tls_sock.sendall(http_req)
    t0 = time.time()
    resp = b""
    while True:
        chunk = tls_sock.recv(4096)
        if not chunk:
            break
        resp += chunk
        if len(resp) > 50000:
            break
    print(f"Received HTTP response ({time.time()-t0:.2f}s): {len(resp)} bytes")
    print("First 200 bytes:", resp[:200])
    tls_sock.close()

if __name__ == '__main__':
    import sys
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 39007
    test_socks_google(port)
