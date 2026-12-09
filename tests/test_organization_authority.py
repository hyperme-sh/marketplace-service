"""Billing creation consults current User scope without cached role authority."""

from datetime import UTC, datetime, timedelta
import json
import uuid
import httpx
import pytest
from fastapi import HTTPException
from marketplace_service.organization_authority import billing_context


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "none",
        "nonce",
        "tenant",
        "subject",
        "stale",
        "redirect",
        "refused",
        "ambiguous",
        "missing",
        "boolean-version",
    ],
)
async def test_billing_owner_reply_binds_verified_caller(monkeypatch, change):
    tenant = uuid.uuid4()
    organization = uuid.uuid4()
    calls = []
    monkeypatch.setenv("USER_AUTHORITY_URL", "https://user-owner.test")

    def reply(request):
        calls.append(request)
        body = json.loads(request.content)
        assert request.headers["Authorization"] == "Bearer caller-session"
        assert request.headers["X-Tenant-ID"] == str(tenant)
        assert "subject" not in body
        if change == "redirect":
            return httpx.Response(307, headers={"Location": "https://wrong.test"})
        if change == "refused":
            return httpx.Response(403)
        if change == "ambiguous":
            return httpx.Response(409)
        value = {
            **body,
            "subject": "current-subject",
            "user_id": str(uuid.uuid4()),
            "organization_id": str(organization),
            "observed_at": datetime.now(UTC).isoformat(),
        }
        if change == "nonce":
            value["request_id"] = str(uuid.uuid4())
        if change == "tenant":
            value["tenant_id"] = str(uuid.uuid4())
        if change == "subject":
            value["subject"] = "wrong"
        if change == "stale":
            value["observed_at"] = (
                datetime.now(UTC) - timedelta(minutes=1)
            ).isoformat()
        if change == "missing":
            value.pop("organization_id")
        if change == "boolean-version":
            value["version"] = True
        return httpx.Response(200, json=value)

    original = httpx.AsyncClient

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
        kwargs["transport"] = httpx.MockTransport(reply)
        return original(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    if change == "none":
        assert (
            await billing_context("Bearer caller-session", tenant, "current-subject")
        ).organization_id == organization
    else:
        with pytest.raises(HTTPException) as error:
            await billing_context("Bearer caller-session", tenant, "current-subject")
        assert error.value.status_code == (
            {"refused": 403, "ambiguous": 409}.get(change, 503)
        )
    assert len(calls) == 1


