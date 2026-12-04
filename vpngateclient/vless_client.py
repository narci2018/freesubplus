import socket, struct, uuid, urllib.parse

def vless_request(port: int, user_uuid: str, target_host: str, target_port: int, payload: bytes, timeout: float = 10.0) -> bytes:
    s = socket.socket()
    s.settimeout(timeout)
    s.connect(("127.0.0.1", port))

    u_bytes = uuid.UUID(user_uuid).bytes
    host_bytes = target_host.encode("utf-8")
    
    # 构造 VLESS 握手头部 (协议版本 0)
    # version: 0x00
    # uuid: 16 bytes
    # addons length: 0x00
    # command: 0x01 (TCP)
    # port: 2 bytes big-endian
    # address type: 0x02 (domain)
    # domain length: 1 byte
    # domain: host_bytes
    header = bytearray([0x00])
    header.extend(u_bytes)
    header.append(0x00) # addons len
    header.append(0x01) # command TCP
    header.extend(struct.pack("!H", target_port))
    header.append(0x02) # domain
    header.append(len(host_bytes))
    header.extend(host_bytes)
    
    s.sendall(header + payload)
    
    # 接收响应
    resp = b""
    while True:
        try:
            chunk = s.recv(4096)
            if not chunk:
                break
            resp += chunk
        except socket.timeout:
            break
        except Exception:
            break
    s.close()
    return resp

print('vless_request defined successfully')
