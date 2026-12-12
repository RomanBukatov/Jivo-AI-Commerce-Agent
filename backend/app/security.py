from datetime import datetime
from hmac import compare_digest
from ipaddress import ip_address
from socket import inet_aton
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .schemas import utc_timestamp

MASK = "********"
SECRETS = {"api_key", "jivo_bot_token", "cscart_api_key", "retailcrm_api_key", "cdek_client_secret"}


def validate_outbound_url(value, *, app_env="production"):
    if not value:
        return value
    url = urlsplit(value)
    schemes = {"https", "http"} if app_env.casefold() == "test" else {"https"}
    if (url.scheme not in schemes or not value.startswith(f"{url.scheme}://")
            or not url.hostname or url.username is not None
            or url.password is not None or url.query or url.fragment or url.port == 0
            or any(c.isspace() or ord(c) < 32 for c in value) or "\\" in value):
        raise ValueError("Invalid outbound API URL")
    host = url.hostname.rstrip(".")
    if not host or host == "localhost" or host.endswith(".localhost") or "%" in host:
        raise ValueError("Invalid outbound API host")
    try:
        address = ip_address(host)
    except ValueError:
        # Resolvers may also accept abbreviated, octal and hexadecimal IPv4.
        try:
            address = ip_address(inet_aton(host))
        except OSError:
            return value.rstrip("/")
    address = getattr(address, "ipv4_mapped", None) or address
    if not address.is_global or address.is_multicast or address.is_reserved:
        raise ValueError("Invalid outbound API host")
    return value.rstrip("/")


def outbound_origin(value):
    url = urlsplit(value)
    host = url.hostname
    return url.scheme, host.rstrip(".") if host else None, url.port or {"https": 443, "http": 80}.get(url.scheme)


def mask_secret(value):
    return MASK if value else ""


def verify(actual, expected):
    if not expected or not compare_digest((actual or "").encode(), expected.encode()):
        raise HTTPException(401, "Unauthorized")


async def admin(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))):
    config = request.app.state.config
    verify(auth.credentials if auth else "", config.admin_api_token.get_secret_value())


def record(row):
    fields = {}
    for column in row.__table__.columns:
        if column.name == "pending":
            continue
        value = getattr(row, column.name)
        if column.name in SECRETS:
            value = mask_secret(value)
        elif isinstance(value, datetime):
            value = utc_timestamp(value)
        fields[column.name] = value
    return fields
