#!/usr/bin/env python3
"""Find RTSP endpoints on an authorized 192.168.x.x network and export their IPs."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import ipaddress
import os
import re
import socket
import time
from pathlib import Path
from typing import Optional


def parse_digest(value: str) -> dict[str, str]:
    match = re.search(r"Digest\s+(.+)", value, re.IGNORECASE)
    if not match:
        return {}
    return {
        key.lower(): (quoted or unquoted)
        for key, quoted, unquoted in re.findall(
            r'(\w+)=(?:"([^"]*)"|([^,\s]+))', match.group(1)
        )
    }


def rtsp_request(ip: str, port: int, method: str, auth_header: str = "") -> tuple[int, str]:
    request = (
        f"{method} rtsp://{ip}:{port}/ RTSP/1.0\r\n"
        "CSeq: 1\r\n"
        "User-Agent: AiCameraVisor-RTSP-Scanner/1.0\r\n"
        + (f"{auth_header}\r\n" if auth_header else "")
        + "\r\n"
    )
    with socket.create_connection((ip, port), timeout=1.2) as sock:
        sock.settimeout(1.5)
        sock.sendall(request.encode("ascii", errors="ignore"))
        response = sock.recv(8192).decode("latin-1", errors="replace")
    first = response.splitlines()[0] if response else ""
    match = re.match(r"RTSP/\d(?:\.\d)?\s+(\d{3})", first)
    return (int(match.group(1)), response) if match else (0, response)


def digest_header(username: str, password: str, challenge: str, uri: str) -> str:
    fields = parse_digest(challenge)
    realm, nonce = fields.get("realm"), fields.get("nonce")
    if not realm or not nonce:
        return ""
    qop_values = fields.get("qop", "auth").split(",")
    qop = "auth" if "auth" in qop_values else ""
    if not qop:
        return ""
    cnonce = hashlib.md5(f"{time.time_ns()}:{username}".encode()).hexdigest()[:16]
    nc = "00000001"
    ha1 = hashlib.md5(f"{username}:{realm}:{password}".encode()).hexdigest()
    ha2 = hashlib.md5(f"OPTIONS:{uri}".encode()).hexdigest()
    response = hashlib.md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}".encode()).hexdigest()
    return (
        f'Authorization: Digest username="{username}", realm="{realm}", '
        f'nonce="{nonce}", uri="{uri}", algorithm=MD5, response="{response}", '
        f'qop={qop}, nc={nc}, cnonce="{cnonce}"'
    )


def probe(ip: str, ports: list[int], username: str, password: str) -> Optional[str]:
    for port in ports:
        try:
            status, response = rtsp_request(ip, port, "OPTIONS")
            # A syntactically valid RTSP response confirms an RTSP service.
            if status == 0:
                continue
            if status == 401 and username:
                challenge = next(
                    (line.split(":", 1)[1].strip() for line in response.splitlines()
                     if line.lower().startswith("www-authenticate:")),
                    "",
                )
                auth = ""
                if challenge.lower().startswith("digest"):
                    auth = digest_header(username, password, challenge, f"rtsp://{ip}:{port}/")
                elif challenge.lower().startswith("basic"):
                    import base64
                    token = base64.b64encode(f"{username}:{password}".encode()).decode()
                    auth = f"Authorization: Basic {token}"
                if auth:
                    status, _ = rtsp_request(ip, port, "OPTIONS", auth)
            if status in {200, 201, 202, 204, 301, 302, 400, 401, 403, 404, 405, 454, 455, 457}:
                return ip
        except (OSError, TimeoutError):
            continue
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan an authorized 192.168.x.x network for RTSP cameras."
    )
    parser.add_argument("--network", default="192.168.0.0/16",
                        help="IPv4 network, default: 192.168.0.0/16")
    parser.add_argument("--ports", default="554,8554,10554",
                        help="Comma-separated RTSP ports, default: 554,8554,10554")
    parser.add_argument("--username", default=os.getenv("RTSP_USERNAME", ""))
    parser.add_argument("--password", default=os.getenv("RTSP_PASSWORD", ""))
    parser.add_argument("--workers", type=int, default=256)
    parser.add_argument("--timeout", type=float, default=1.2,
                        help="Connection timeout in seconds (reserved for tuning)")
    parser.add_argument("--output", default="output/camera_ips.txt",
                        help="Output TXT file, one IP per line")
    args = parser.parse_args()

    network = ipaddress.ip_network(args.network, strict=False)
    if network.version != 4 or not str(network.network_address).startswith("192.168."):
        parser.error("Only IPv4 networks inside 192.168.0.0/16 are allowed.")
    ports = [int(value) for value in args.ports.split(",")]
    if not ports or any(port < 1 or port > 65535 for port in ports):
        parser.error("Invalid RTSP port list.")
    workers = max(1, min(args.workers, 512))

    hosts = (str(address) for address in network.hosts())
    found: set[str] = set()
    total = network.num_addresses - 2 if network.prefixlen < 31 else network.num_addresses
    print(f"Scanning {network} ({total} addresses), RTSP ports: {ports}")

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(probe, ip, ports, args.username, args.password) for ip in hosts]
        completed = 0
        for future in concurrent.futures.as_completed(futures):
            completed += 1
            result = future.result()
            if result:
                found.add(result)
                print(f"[RTSP] {result}")
            if completed % 1024 == 0:
                print(f"Progress: {completed}/{total}; found: {len(found)}")

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("".join(f"{ip}\n" for ip in sorted(found, key=ipaddress.ip_address)),
                      encoding="utf-8")
    print(f"Done. Found: {len(found)}. Saved: {output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
