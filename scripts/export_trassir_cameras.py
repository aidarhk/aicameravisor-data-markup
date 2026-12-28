#!/usr/bin/env python3
"""Export configured TRASSIR IP cameras as IP-address/name pairs."""

from __future__ import annotations

import argparse
import csv
import ipaddress
import json
import re
import os
import ssl
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class TrassirError(RuntimeError):
    pass



def load_env_file(path: Path) -> None:
    """Load KEY=VALUE pairs without overriding variables already set in the process."""
    if not path.is_file():
        return
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise TrassirError(f"Некорректная строка {line_number} в {path}: ожидалось KEY=VALUE")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise TrassirError(f"Некорректное имя переменной в {path}, строка {line_number}")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        os.environ.setdefault(key, value)


class TrassirClient:
    def __init__(
        self,
        host: str,
        port: int,
        username: str = "",
        password: str = "",
        sdk_password: str = "",
        timeout: float = 10.0,
        verify_tls: bool = False,
    ) -> None:
        self.base_url = f"https://{host}:{port}"
        self.username = username
        self.password = password
        self.sdk_password = sdk_password
        self.timeout = timeout
        self.sid = ""
        self.context = ssl.create_default_context() if verify_tls else ssl._create_unverified_context()

    def _request(self, path: str, params: dict[str, str] | None = None) -> Any:
        query = dict(params or {})
        if self.sid:
            query["sid"] = self.sid
        elif self.sdk_password:
            query["password"] = self.sdk_password
        url = f"{self.base_url}/{path.lstrip('/')}"
        if query:
            url += "?" + urlencode(query)
        request = Request(url, headers={"User-Agent": "AiCameraVisor-DataMarkup/1.0"})
        try:
            with urlopen(request, timeout=self.timeout, context=self.context) as response:
                raw = response.read().decode("utf-8-sig")
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise TrassirError(f"TRASSIR HTTP {exc.code} для /{path}: {detail}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise TrassirError(f"Не удалось обратиться к TRASSIR /{path}: {exc}") from exc
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise TrassirError(f"TRASSIR вернул не JSON для /{path}: {raw[:300]}") from exc
        if isinstance(data, dict):
            success = data.get("success")
            if data.get("error_code") or success is False or success == 0:
                raise TrassirError(f"TRASSIR отклонил /{path}: {data}")
        return data

    def login(self) -> None:
        if self.sdk_password:
            return
        if not self.username or not self.password:
            raise TrassirError("Укажите TRASSIR_USERNAME/TRASSIR_PASSWORD или SDK password.")
        result = self._request("login", {"username": self.username, "password": self.password})
        if not isinstance(result, dict):
            raise TrassirError(
                f"TRASSIR вернул неожиданный ответ на /login: {type(result).__name__}"
            )
        success = result.get("success")
        if result.get("error_code") or success is False or success == 0:
            raise TrassirError(f"TRASSIR отклонил авторизацию /login: {result}")
        sid = result.get("sid")
        if not sid:
            raise TrassirError(
                "TRASSIR не вернул sid после /login. "
                f"Ответ сервера: {result}"
            )
        self.sid = str(sid)

    def get(self, path: str) -> Any:
        try:
            return self._request(path)
        except TrassirError as exc:
            if "no session" not in str(exc).lower() or self.sdk_password:
                raise
            self.sid = ""
            self.login()
            return self._request(path)


def setting_value(client: TrassirClient, path: str) -> str:
    try:
        value = client.get(path)
    except TrassirError:
        return ""
    if isinstance(value, dict):
        value = value.get("value", value.get("values", ""))
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value).strip() if value is not None else ""


def _extract_ipv4(value: str) -> str:
    for candidate in re.findall(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", value):
        try:
            return str(ipaddress.IPv4Address(candidate))
        except ipaddress.AddressValueError:
            continue
    return ""


def _export_from_channels(client: TrassirClient, reason: str) -> tuple[list[dict[str, str]], list[str]]:
    """Fallback for accounts that can list channels but cannot read the object tree."""
    payload = client.get("channels")
    if not isinstance(payload, dict):
        raise TrassirError(f"Неожиданный формат /channels: {type(payload).__name__}")
    rows: list[dict[str, str]] = []
    warnings = [f"Не удалось прочитать /objects/ ({reason}); использован запасной способ через /channels."]
    seen: set[str] = set()
    for group in ("channels", "remote_channels", "zombies"):
        for channel in payload.get(group, []) or []:
            if not isinstance(channel, dict):
                continue
            guid = str(channel.get("guid") or "").strip()
            if not guid or guid in seen:
                continue
            seen.add(guid)
            name = str(channel.get("name") or guid)
            address = setting_value(client, f"settings/channels/{guid}/info/address_video_main")
            if not address:
                address = setting_value(client, f"settings/channels/{guid}/info/address_video_raw")
            ip = _extract_ipv4(address)
            rows.append({
                "ip": ip or "UNKNOWN",
                "name": name,
                "guid": guid,
                "enabled": "unknown",
                "channels": name,
            })
            if not ip:
                warnings.append(
                    f"{name} (GUID {guid}): IP не найден в address_video_main/address_video_raw."
                )
    rows.sort(key=lambda row: (row["ip"] == "UNKNOWN", row["ip"], row["name"].casefold()))
    return rows, warnings


def export_cameras(client: TrassirClient) -> tuple[list[dict[str, str]], list[str]]:
    try:
        objects = client.get("objects/")
    except TrassirError as exc:
        return _export_from_channels(client, str(exc))
    if not isinstance(objects, list):
        return _export_from_channels(client, f"неожиданный формат /objects/: {type(objects).__name__}")

    devices = {
        str(item.get("guid")): item
        for item in objects
        if isinstance(item, dict) and item.get("class") == "IP Device" and item.get("guid")
    }
    channels_by_device: dict[str, list[str]] = {}
    for item in objects:
        if not isinstance(item, dict) or item.get("class") != "Channel":
            continue
        parent = str(item.get("parent") or "")
        if parent in devices:
            channels_by_device.setdefault(parent, []).append(str(item.get("name") or item.get("guid") or ""))

    rows: list[dict[str, str]] = []
    warnings: list[str] = []
    for guid, device in devices.items():
        prefix = f"settings/ip_cameras/{guid}"
        name = setting_value(client, f"{prefix}/name") or str(device.get("name") or guid)
        ip = setting_value(client, f"{prefix}/connection_ip")
        enabled = setting_value(client, f"{prefix}/grabber_enabled")
        if not enabled:
            enabled = setting_value(client, f"{prefix}/channels_enabled")
        channels = sorted({name for name in channels_by_device.get(guid, []) if name})
        if not ip:
            warnings.append(
                f"{name} (GUID {guid}): TRASSIR не предоставил connection_ip; "
                "проверьте права пользователя на настройки IP-устройств."
            )
        rows.append({
            "ip": ip or "UNKNOWN",
            "name": name,
            "guid": guid,
            "enabled": enabled or "unknown",
            "channels": ", ".join(channels),
        })

    rows.sort(key=lambda row: (row["ip"] == "UNKNOWN", row["ip"], row["name"].casefold()))
    return rows, warnings


def main() -> int:
    env_file = Path(os.getenv("TRASSIR_ENV_FILE", Path(__file__).resolve().parents[1] / ".env.trassir"))
    try:
        load_env_file(env_file)
    except (OSError, TrassirError) as exc:
        print(f"[ERROR] Не удалось прочитать файл настроек {env_file}: {exc}", file=sys.stderr)
        return 2

    parser = argparse.ArgumentParser(
        description="Получить из TRASSIR список IP-камер и их названий."
    )
    parser.add_argument("--env-file", default=str(env_file), help="Путь к отдельному файлу настроек TRASSIR")
    parser.add_argument("--host", default=os.getenv("TRASSIR_HOST", ""),
                        help="IP/имя TRASSIR-сервера (или TRASSIR_HOST)")
    parser.add_argument("--port", type=int, default=int(os.getenv("TRASSIR_SDK_PORT", "8080")))
    parser.add_argument("--username", default=os.getenv("TRASSIR_USERNAME", ""))
    parser.add_argument("--password", default=os.getenv("TRASSIR_PASSWORD", ""))
    parser.add_argument("--sdk-password", default=os.getenv("TRASSIR_SDK_PASSWORD", ""),
                        help="SDK password; альтернативно логину обычного пользователя")
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument("--verify-tls", action="store_true",
                        help="Проверять TLS-сертификат (по умолчанию для локального TRASSIR отключено)")
    parser.add_argument("--output", default="output/trassir_cameras.csv",
                        help="CSV-файл с результатом")
    parser.add_argument("--txt", default="output/trassir_cameras.txt",
                        help="TXT-файл в формате IP<TAB>название")
    args = parser.parse_args()

    if not args.host:
        parser.error("Укажите --host или переменную TRASSIR_HOST.")
    if not 1 <= args.port <= 65535:
        parser.error("--port должен быть в диапазоне 1..65535.")
    if args.timeout <= 0:
        parser.error("--timeout должен быть положительным числом.")

    client = TrassirClient(
        args.host, args.port, args.username, args.password,
        args.sdk_password, args.timeout, args.verify_tls,
    )
    try:
        client.login()
        rows, warnings = export_cameras(client)
    except TrassirError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        print(
            "Проверьте адрес/порт, доступность SDK и правильность учётных данных. "
            "Для обычной учётной записи TRASSIR должен вернуть sid из /login; "
            "для чтения IP-адресов через /objects/ также требуются права на "
            "дерево объектов и настройки IP-устройств. Отдельный SDK password "
            "можно передать через TRASSIR_SDK_PASSWORD.",
            file=sys.stderr,
        )
        return 2

    output = Path(args.output)
    txt_output = Path(args.txt)
    output.parent.mkdir(parents=True, exist_ok=True)
    txt_output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["ip", "name", "guid", "enabled", "channels"])
        writer.writeheader()
        writer.writerows(rows)
    with txt_output.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(f"{row['ip']}\t{row['name']}\n")

    print(f"TRASSIR: {args.host}:{args.port}")
    print(f"IP-устройств: {len(rows)}")
    print(f"CSV: {output.resolve()}")
    print(f"TXT: {txt_output.resolve()}")
    for row in rows:
        print(f"{row['ip']:>15}  {row['name']}  [enabled={row['enabled']}]")
    for warning in warnings:
        print(f"[WARN] {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
