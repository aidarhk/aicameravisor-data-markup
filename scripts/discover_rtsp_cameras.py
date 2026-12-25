from __future__ import annotations

import argparse
import asyncio
import csv
import getpass
import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_PATHS = [
    "/Streaming/Channels/101",
    "/Streaming/Channels/102",
    "/cam/realmonitor?channel=1&subtype=0",
    "/cam/realmonitor?channel=1&subtype=1",
    "/h264Preview_01_main",
    "/h264Preview_01_sub",
    "/live",
    "/live/ch00_0",
    "/live/ch1",
    "/stream1",
    "/stream",
    "/11",
    "/12",
    "/user=admin_password=tlJwpbo6_channel=1_stream=0.sdp",
    "/media/video1",
    "/video1",
    "/ch0_0.h264",
    "/",
]

HEADER_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*=\s*(?:\"([^\"]*)\"|([^,\s]+))")


def md5_hex(value: str) -> str:
    return hashlib.md5(value.encode("utf-8"), usedforsecurity=False).hexdigest()


def parse_digest_challenge(value: str) -> dict[str, str]:
    scheme, _, rest = value.partition(" ")
    if scheme.lower() != "digest":
        return {}
    result: dict[str, str] = {}
    while rest:
        rest = rest.lstrip(" ,")
        match = HEADER_RE.match(rest)
        if not match:
            break
        result[match.group(1).lower()] = match.group(2) if match.group(2) is not None else match.group(3)
        rest = rest[match.end():]
    return result


def make_digest_header(username: str, password: str, uri: str, challenge: dict[str, str]) -> str | None:
    realm = challenge.get("realm")
    nonce = challenge.get("nonce")
    if not realm or not nonce or challenge.get("algorithm", "MD5").upper() != "MD5":
        return None
    qop_values = challenge.get("qop", "")
    if qop_values and "auth" not in [item.strip().lower() for item in qop_values.split(",")]:
        return None

    cnonce = secrets.token_hex(12)
    nc = "00000001"
    ha1 = md5_hex(f"{username}:{realm}:{password}")
    ha2 = md5_hex(f"DESCRIBE:{uri}")
    if qop_values:
        response = md5_hex(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
        fields = (
            f'username="{username}", realm="{realm}", nonce="{nonce}", uri="{uri}", '
            f'response="{response}", algorithm=MD5, qop=auth, nc={nc}, cnonce="{cnonce}"'
        )
    else:
        response = md5_hex(f"{ha1}:{nonce}:{ha2}")
        fields = (
            f'username="{username}", realm="{realm}", nonce="{nonce}", uri="{uri}", '
            f'response="{response}", algorithm=MD5'
        )
    if challenge.get("opaque"):
        fields += f', opaque="{challenge["opaque"]}"'
    return "Digest " + fields


async def read_rtsp_response(reader: asyncio.StreamReader) -> tuple[int, dict[str, str], bytes]:
    raw_headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=3.0)
    lines = raw_headers.decode("latin-1", errors="replace").split("\r\n")
    parts = lines[0].split(" ", 2)
    if len(parts) < 2 or not parts[1].isdigit():
        raise ValueError("Invalid RTSP status line")
    status = int(parts[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    length = int(headers.get("content-length", "0") or "0")
    body = await asyncio.wait_for(reader.readexactly(length), timeout=3.0) if length else b""
    return status, headers, body


async def describe(host: str, port: int, path: str, username: str, password: str) -> dict | None:
    url = f"rtsp://{host}:{port}{path}"
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=1.2)
        try:
            for attempt in range(2):
                cseq = attempt + 1
                request = (
                    f"DESCRIBE {url} RTSP/1.0\r\n"
                    f"CSeq: {cseq}\r\n"
                    "User-Agent: AiCameraVisor-Data-Markup/1.0\r\n"
                    "Accept: application/sdp\r\n"
                )
                if attempt == 1:
                    auth = make_digest_header(username, password, url, challenge)
                    if auth:
                        request += f"Authorization: {auth}\r\n"
                    else:
                        import base64
                        token = base64.b64encode(f"{username}:{password}".encode()).decode()
                        request += f"Authorization: Basic {token}\r\n"
                writer.write((request + "\r\n").encode("utf-8"))
                await asyncio.wait_for(writer.drain(), timeout=2.0)
                status, headers, body = await read_rtsp_response(reader)
                if status == 401 and attempt == 0:
                    challenge = parse_digest_challenge(headers.get("www-authenticate", ""))
                    continue
                if status == 200 and (b"v=" in body or "application/sdp" in headers.get("content-type", "").lower()):
                    return {
                        "ip": host,
                        "port": port,
                        "url": url,
                        "path": path,
                        "status": status,
                        "server": headers.get("server", ""),
                        "authenticated": True,
                    }
                return None
        finally:
            writer.close()
            await writer.wait_closed()
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
        return None
    return None


async def scan_host(host: str, ports: list[int], paths: list[str], username: str, password: str,
                    semaphore: asyncio.Semaphore) -> list[dict]:
    found: list[dict] = []
    for port in ports:
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=0.8)
            writer.close()
            await writer.wait_closed()
        except (OSError, asyncio.TimeoutError):
            continue

        for path in paths:
            async with semaphore:
                result = await describe(host, port, path, username, password)
            if result:
                found.append(result)
                break
    return found


async def run_scan(network: ipaddress.IPv4Network, ports: list[int], paths: list[str],
                   username: str, password: str, concurrency: int) -> list[dict]:
    semaphore = asyncio.Semaphore(concurrency)
    hosts = [str(ip) for ip in network.hosts()]
    total = len(hosts)
    completed = 0
    results: list[dict] = []
    lock = asyncio.Lock()

    async def worker(host: str):
        nonlocal completed
        items = await scan_host(host, ports, paths, username, password, semaphore)
        async with lock:
            completed += 1
            if items:
                results.extend(items)
                for item in items:
                    print(f"[FOUND] {item['ip']}:{item['port']}  {item['url']}")
            if completed % 256 == 0 or completed == total:
                print(f"[SCAN] Проверено адресов: {completed}/{total}; камер: {len(results)}")

    await asyncio.gather(*(worker(host) for host in hosts))
    return sorted(results, key=lambda item: (ipaddress.ip_address(item["ip"]), item["port"]))


def save_results(results: list[dict], json_path: Path, csv_path: Path) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "count": len(results),
        "cameras": results,
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    fields = ["ip", "port", "url", "path", "status", "server", "authenticated"]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(results)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Поиск доступных RTSP-камер в локальной сети 192.168.* с проверкой авторизации."
    )
    parser.add_argument("--network", default="192.168.1.0/24",
                        help="IPv4-сеть в CIDR, например 192.168.1.0/24 или 192.168.0.0/16")
    parser.add_argument("--ports", default="554,8554,10554",
                        help="RTSP-порты через запятую (по умолчанию: 554,8554,10554)")
    parser.add_argument("--username", default=os.getenv("RTSP_USERNAME", ""),
                        help="Логин камеры; если не указан, будет запрошен")
    parser.add_argument("--paths-file", type=Path,
                        help="Дополнительные RTSP-пути, по одному на строку")
    parser.add_argument("--concurrency", type=int, default=128,
                        help="Количество одновременных проверок (1–512)")
    parser.add_argument("--json", type=Path, default=Path("output/cameras_found.json"))
    parser.add_argument("--csv", type=Path, default=Path("output/cameras_found.csv"))
    args = parser.parse_args()

    try:
        network = ipaddress.ip_network(args.network, strict=False)
        if not isinstance(network, ipaddress.IPv4Network):
            raise ValueError("Поддерживается только IPv4.")
        first_two = str(network.network_address).split(".")[:2]
        if first_two != ["192", "168"]:
            raise ValueError("Разрешено сканировать только сети 192.168.*.*.")
        if network.prefixlen < 16:
            raise ValueError("Сеть должна быть не шире 192.168.0.0/16.")
        ports = sorted({int(item.strip()) for item in args.ports.split(",")})
        if not ports or any(port < 1 or port > 65535 for port in ports):
            raise ValueError("Некорректный список портов.")
        if not 1 <= args.concurrency <= 512:
            raise ValueError("concurrency должен быть в диапазоне 1–512.")
    except ValueError as exc:
        parser.error(str(exc))

    username = args.username or input("Логин камеры: ").strip()
    password = getpass.getpass("Пароль камеры (ввод скрыт): ")
    if not username:
        parser.error("Логин не может быть пустым.")

    paths = list(DEFAULT_PATHS)
    if args.paths_file:
        try:
            extra = [line.strip() for line in args.paths_file.read_text(encoding="utf-8").splitlines()
                     if line.strip() and not line.lstrip().startswith("#")]
        except OSError as exc:
            parser.error(f"Не удалось прочитать файл путей: {exc}")
        paths.extend(path if path.startswith("/") else "/" + path for path in extra)
    paths = list(dict.fromkeys(paths))

    print(f"Сеть: {network}; портов: {ports}; RTSP-путей: {len(paths)}")
    print("Проверяются только адреса 192.168.*.*. Пароль не сохраняется.")
    results = asyncio.run(run_scan(network, ports, paths, username, password, args.concurrency))
    save_results(results, args.json, args.csv)
    print(f"\nГотово. Найдено камер: {len(results)}")
    print(f"JSON: {args.json}")
    print(f"CSV:  {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
