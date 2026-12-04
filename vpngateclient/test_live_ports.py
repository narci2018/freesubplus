import socks, time

ports = [30001, 30002, 30003, 30004, 30005, 30006, 30007, 30008, 30009, 30010]
for p in ports:
    s = socks.socksocket()
    s.set_proxy(socks.SOCKS5, '127.0.0.1', p)
    s.settimeout(3.5)
    t0 = time.time()
    try:
        s.connect(('cp.cloudflare.com', 80))
        s.sendall(b'HEAD /generate_204 HTTP/1.1\r\nHost: cp.cloudflare.com\r\nConnection: close\r\n\r\n')
        resp = s.recv(128)
        print(f"Port {p}: SUCCESS {time.time()-t0:.2f}s | {resp[:30]}")
    except Exception as e:
        print(f"Port {p}: FAILED {time.time()-t0:.2f}s | {e}")
    finally:
        s.close()
