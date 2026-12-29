#!/usr/bin/env python3
"""Authenticate an LDAP user and export their non-secret directory attributes."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import ssl
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

try:
    from ldap3 import ALL_ATTRIBUTES, Connection, Server, Tls, SUBTREE
    from ldap3.utils.conv import escape_filter_chars
except ImportError:
    print("Missing dependency: install it with 'pip install ldap3'", file=sys.stderr)
    raise SystemExit(2)


SENSITIVE_ATTRS = {
    "userpassword", "unicodepwd", "supplementalcredentials", "dbcspwd",
    "ntpasswordhistory", "lmpassword", "nths", "lmhash", "nthash",
}


def load_env_file(path: Path) -> None:
    """Load KEY=VALUE pairs without overriding the current process environment."""
    if not path.is_file():
        return
    for line_number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise ValueError(f"Invalid line {line_number} in {path}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"Invalid environment variable name on line {line_number}")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        os.environ.setdefault(key, value)


def env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name, str(default)).strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError(f"{name} must be true or false")


def make_server() -> Server:
    url = os.getenv("LDAP_URL", "").strip()
    if not url:
        raise ValueError("LDAP_URL is not set")
    parsed = urlparse(url)
    if parsed.scheme not in {"ldap", "ldaps"} or not parsed.hostname:
        raise ValueError("LDAP_URL must look like ldap://host:389 or ldaps://host:636")
    ca_path = os.getenv("LDAP_CA_CERT_PATH", "").strip() or None
    tls = Tls(
        validate=ssl.CERT_REQUIRED,
        ca_certs_file=ca_path,
    )
    return Server(
        parsed.hostname,
        port=parsed.port or (636 if parsed.scheme == "ldaps" else 389),
        use_ssl=parsed.scheme == "ldaps",
        tls=tls,
        connect_timeout=10,
        get_info=None,
    )


def json_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def main() -> int:
    env_file = Path(os.getenv("LDAP_ENV_FILE", Path(__file__).resolve().parents[1] / ".env.ldap"))
    try:
        load_env_file(env_file)
        server = make_server()
        search_base = os.getenv("LDAP_USER_SEARCH_BASE", "").strip()
        bind_dn = os.getenv("LDAP_BIND_DN", "").strip()
        bind_password = os.getenv("LDAP_BIND_CREDENTIALS", "")
        if not search_base:
            raise ValueError("LDAP_USER_SEARCH_BASE is not set")
        if bool(bind_dn) != bool(bind_password):
            raise ValueError("Set both LDAP_BIND_DN and LDAP_BIND_CREDENTIALS, or leave both empty")

        login = input("LDAP username: ").strip()
        if not login:
            raise ValueError("Username cannot be empty")
        user_password = getpass.getpass("LDAP password: ")
        if not user_password:
            raise ValueError("Password cannot be empty")

        use_username = env_bool("LDAP_LOGIN_USES_USERNAME", True)
        login_attribute = os.getenv(
            "LDAP_USERNAME" if use_username else "LDAP_ID",
            "sAMAccountName",
        ).strip()
        if not login_attribute or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]*", login_attribute):
            raise ValueError("LDAP_USERNAME / LDAP_ID must be a simple LDAP attribute name")

        escaped_login = escape_filter_chars(login)
        search_filter = os.getenv("LDAP_SEARCH_FILTER", "").strip()
        if not search_filter:
            search_filter = f"(&(objectCategory=person)(objectClass=user)({login_attribute}={{username}}))"
        search_filter = (
            search_filter.replace("{username}", escaped_login)
            .replace("{login}", escaped_login)
            .replace("{id}", escaped_login)
        )

        reader = Connection(
            server,
            user=bind_dn or None,
            password=bind_password or None,
            auto_bind=True,
            read_only=True,
            raise_exceptions=True,
        )
        try:
            reader.search(
                search_base=search_base,
                search_filter=search_filter,
                search_scope=SUBTREE,
                attributes=ALL_ATTRIBUTES,
                size_limit=2,
            )
            entries = list(reader.entries)
            if not entries:
                raise ValueError("No user found. Check LDAP_SEARCH_FILTER and LDAP_USER_SEARCH_BASE.")
            if len(entries) != 1:
                raise ValueError("More than one user matched. Narrow LDAP_SEARCH_FILTER.")
            entry = entries[0]
            user_dn = entry.entry_dn
            raw_attributes = entry.entry_attributes_as_dict
        finally:
            reader.unbind()

        # Verify the supplied password by binding as the exact DN returned by the directory.
        auth = Connection(
            server,
            user=user_dn,
            password=user_password,
            auto_bind=True,
            read_only=True,
            raise_exceptions=True,
        )
        auth.unbind()

        attributes: dict[str, Any] = {}
        omitted: list[str] = []
        for name, value in raw_attributes.items():
            if name.lower() in SENSITIVE_ATTRS or any(
                marker in name.lower() for marker in ("password", "credential", "secret", "hash")
            ):
                omitted.append(name)
                continue
            attributes[name] = json_value(value)

        id_attr = os.getenv("LDAP_ID", "sAMAccountName").strip()
        username_attr = os.getenv("LDAP_USERNAME", "sAMAccountName").strip()
        email_attr = os.getenv("LDAP_EMAIL", "mail").strip()
        full_name_attr = os.getenv("LDAP_FULL_NAME", "displayName").strip()

        def first(attr: str) -> Any:
            value = attributes.get(attr)
            return value[0] if isinstance(value, list) and value else value

        result = {
            "authenticated": True,
            "dn": user_dn,
            "id": first(id_attr),
            "username": first(username_attr),
            "full_name": first(full_name_attr),
            "email": first(email_attr),
            "attributes": attributes,
            "omitted_sensitive_attributes": omitted,
        }
        output = Path("output/ldap_user_info.json")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        print(f"\nSaved: {output.resolve()}")
        return 0
    except Exception as exc:
        # Never print credentials or connection objects.
        print(f"[LDAP ERROR] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
