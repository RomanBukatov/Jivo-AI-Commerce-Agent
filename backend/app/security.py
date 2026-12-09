from datetime import datetime
from hmac import compare_digest
from .schemas import utc_timestamp

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

MASK = "********"
SECRETS = {"api_key", "jivo_bot_token", "cscart_api_key", "retailcrm_api_key", "cdek_client_secret"}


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
