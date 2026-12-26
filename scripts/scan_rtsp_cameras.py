#!/usr/bin/env python3
"""Find RTSP endpoints on an authorized 192.168.x.x network and save one labeled frame per endpoint."""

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
from urllib.parse import quote

import cv2
import numpy as np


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


def probe(ip: str, ports: list[int], username: str, password: str) -> Optional[tuple[str, int]]:
    for port in ports:
        try:
            status, response = rtsp_request(ip, port, "OPTIONS")
            if status == 0:
                continue
            if status == 401 and username:
                # A first 401 is the normal RTSP challenge; retry using every
                # advertised scheme (some cameras advertise Basic and Digest).
                import base64
                challenges = [
                    line.split(":", 1)[1].strip()
                    for line in response.splitlines()
                    if line.lower().startswith("www-authenticate:")
                ]
                auth_headers = []
                for challenge in challenges:
                    if challenge.lower().startswith("digest"):
                        header = digest_header(username, password, challenge, f"rtsp://{ip}:{port}/")
                        if header:
                            auth_headers.append(header)
                    elif challenge.lower().startswith("basic"):
                        token = base64.b64encode(f"{username}:{password}".encode()).decode()
                        auth_headers.append(f"Authorization: Basic {token}")
                for auth in auth_headers:
                    status, authenticated_response = rtsp_request(ip, port, "OPTIONS", auth)
                    if status != 401:
                        break
            if status in {200, 201, 202, 204, 301, 302, 400, 401, 403, 404, 405, 454, 455, 457}:
                return ip, port
        except (OSError, TimeoutError):
            continue
    return None


def labeled_frame(frame: np.ndarray, ip: str) -> np.ndarray:
    """Draw the IP in a solid white rectangle in the upper-left corner."""
    result = frame.copy()
    font = cv2.FONT_HERSHEY_SIMPLEX
    scale, thickness = 0.75, 2
    (text_width, text_height), baseline = cv2.getTextSize(ip, font, scale, thickness)
    x, y = 12, 12
    padding = 9
    cv2.rectangle(
        result,
        (x, y),
        (x + text_width + padding * 2, y + text_height + baseline + padding * 2),
        (255, 255, 255),
        -1,
    )
    cv2.putText(
        result, ip, (x + padding, y + padding + text_height),
        font, scale, (0, 0, 0), thickness, cv2.LINE_AA,
    )
    return result


def capture_one_frame(
    ip: str,
    port: int,
    username: str,
    password: str,
    timeout_ms: int,
    width: int,
    height: int,
) -> tuple[np.ndarray, bool, str]:
    """Try common RTSP paths; return a black placeholder when no frame can be read."""
    auth = ""
    if username:
        auth = f"{quote(username, safe='')}:{quote(password, safe='')}@"
    base = f"rtsp://{auth}{ip}:{port}"
    paths = (
        "/Streaming/Channels/101",
        "/cam/realmonitor?channel=1&subtype=0",
        "/h264/ch1/main/av_stream",
        "/live",
        "/stream1",
        "/profile1/media.smp",
        "/axis-media/media.amp",
        "/",
    )

    for path in paths:
        url = base + path
        cap = None
        try:
            params = []
            if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
                params += [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, timeout_ms]
            if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
                params += [cv2.CAP_PROP_READ_TIMEOUT_MSEC, timeout_ms]
            if params:
                cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG, params)
            else:
                cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                continue
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            ok, frame = cap.read()
            if ok and frame is not None and frame.size:
                return labeled_frame(frame, ip), True, path
        except Exception:
            pass
        finally:
            if cap is not None:
                cap.release()

    black = np.zeros((height, width, 3), dtype=np.uint8)
    return labeled_frame(black, ip), False, ""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Scan an authorized 192.168.x.x network for RTSP cameras and save one frame per camera."
    )
    parser.add_argument("--network", default="192.168.0.0/16",
                        help="IPv4 network, default: 192.168.0.0/16")
    parser.add_argument("--ports", default="554,8554,10554",
                        help="Comma-separated RTSP ports, default: 554,8554,10554")
    parser.add_argument("--username", default=os.getenv("RTSP_USERNAME", ""))
    parser.add_argument("--password", default=os.getenv("RTSP_PASSWORD", ""))
    parser.add_argument("--workers", type=int, default=256)
    parser.add_argument("--timeout", type=float, default=1.2,
                        help="RTSP connection timeout in seconds")
    parser.add_argument("--output", default="output/camera_ips.txt",
                        help="Output TXT file, one IP per line")
    parser.add_argument("--screenshots", default="output/camera_screenshots",
                        help="Directory for one JPEG snapshot per detected RTSP endpoint")
    parser.add_argument("--snapshot-timeout", type=float, default=2.0,
                        help="Open/read timeout per RTSP path in seconds")
    parser.add_argument("--width", type=int, default=1280,
                        help="Width of black placeholder images")
    parser.add_argument("--height", type=int, default=720,
                        help="Height of black placeholder images")
    args = parser.parse_args()

    network = ipaddress.ip_network(args.network, strict=False)
    if network.version != 4 or not str(network.network_address).startswith("192.168."):
        parser.error("Only IPv4 networks inside 192.168.0.0/16 are allowed.")
    ports = [int(value) for value in args.ports.split(",")]
    if not ports or any(port < 1 or port > 65535 for port in ports):
        parser.error("Invalid RTSP port list.")
    if args.snapshot_timeout <= 0 or args.width <= 0 or args.height <= 0:
        parser.error("Snapshot timeout and image dimensions must be positive.")
    workers = max(1, min(args.workers, 512))

    output = Path(args.output)
    found: set[tuple[str, int]] = set()
    cached_ips: list[str] = []
    if output.is_file():
        for line in output.read_text(encoding="utf-8-sig").splitlines():
            candidate = line.strip()
            try:
                address = ipaddress.ip_address(candidate)
                if address.version == 4 and str(address).startswith("192.168.") and candidate not in cached_ips:
                    cached_ips.append(candidate)
            except ValueError:
                continue

    if cached_ips:
        # Reuse known IPs; do not sweep/ping the network again.
        report_path = Path(args.screenshots) / "report.txt"
        cached_ports: dict[str, set[int]] = {}
        if report_path.is_file():
            for line in report_path.read_text(encoding="utf-8-sig").splitlines()[1:]:
                columns = line.split("\\t")
                if len(columns) >= 2:
                    try:
                        cached_ports.setdefault(columns[0], set()).add(int(columns[1]))
                    except ValueError:
                        pass
        print(f"Using {len(cached_ips)} cached camera IPs from {output}; network scan skipped.")
        for ip in cached_ips:
            candidate_ports = sorted(cached_ports.get(ip, set())) or ports
            result = probe(ip, candidate_ports, args.username, args.password)
            if result:
                found.add(result)
                print(f"[RTSP] {result[0]}:{result[1]}")
            else:
                print(f"[WARN] No RTSP response from cached IP {ip}")
    else:
        hosts = (str(address) for address in network.hosts())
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
                    print(f"[RTSP] {result[0]}:{result[1]}")
                if completed % 1024 == 0:
                    print(f"Progress: {completed}/{total}; found: {len(found)}")

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    # Keep cached IPs even if a camera is temporarily unreachable.
    if found or not cached_ips:
        known_ips = set(cached_ips)
        known_ips.update(ip for ip, _port in found)
        output.write_text(
            "".join(f"{ip}\\n" for ip in sorted(known_ips, key=ipaddress.ip_address)),
            encoding="utf-8",
        )
    print(f"IP list saved: {output.resolve()}")

    screenshot_dir = Path(args.screenshots)
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    report_lines = ["IP\tRTSP port\tFrame status\tRTSP path"]
    timeout_ms = max(100, int(args.snapshot_timeout * 1000))
    for ip, port in sorted(found, key=lambda item: (ipaddress.ip_address(item[0]), item[1])):
        frame, captured, path = capture_one_frame(
            ip, port, args.username, args.password, timeout_ms, args.width, args.height
        )
        image_path = screenshot_dir / f"{ip.replace('.', '_')}.jpg"
        if not cv2.imwrite(str(image_path), frame, [cv2.IMWRITE_JPEG_QUALITY, 92]):
            print(f"[ERROR] Could not save screenshot: {image_path}")
            report_lines.append(f"{ip}\t{port}\tSAVE_ERROR\t")
            continue
        status = "OK" if captured else "BLACK_FRAME_NO_STREAM"
        report_lines.append(f"{ip}\t{port}\t{status}\t{path}")
        print(f"[{'FRAME' if captured else 'BLACK'}] {ip}:{port} -> {image_path}")

    report_path = screenshot_dir / "report.txt"
    report_path.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
    print(f"Done. RTSP endpoints: {len(found)}")
    print(f"Screenshots: {screenshot_dir.resolve()}")
    print(f"Capture report: {report_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
