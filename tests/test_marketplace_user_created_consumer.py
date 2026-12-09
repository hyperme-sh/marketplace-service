"""Tests for user.created consumer (seller profile upsert)."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from api.common.event_types import USER_CREATED_V1
from controlplane_events.envelope import ControlPlaneEventEnvelope
from controlplane_events.payloads.user_created import UserCreatedEvent

from marketplace_service.infrastructure.user_created_consumer import (
    build_user_created_consumer,
)


@pytest.mark.asyncio
async def test_user_created_upserts_seller_profile():
    tid = uuid.uuid4()
    uid = uuid.uuid4()
    mock_session = AsyncMock()
    mock_maker = MagicMock()
    mock_maker.return_value.__aenter__ = AsyncMock(return_value=mock_session)
    mock_maker.return_value.__aexit__ = AsyncMock(return_value=None)

    consumer = build_user_created_consumer("postgresql://localhost/controlplane")

    with patch(
        "marketplace_service.infrastructure.user_created_consumer.get_session_maker",
        return_value=mock_maker,
    ):
        env = ControlPlaneEventEnvelope(
            event_type=USER_CREATED_V1,
            service="user-service",
            tenant_id=tid,
            payload=UserCreatedEvent(
                user_id=uid,
                email="u@example.com",
                tenant_id=str(tid),
            ).to_envelope_payload(),
        )
        await consumer.handle_message(
            key=None,
            value=env.model_dump_json().encode("utf-8"),
            headers={},
        )

    mock_session.execute.assert_awaited()
    mock_session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_user_created_skips_without_tenant_envelope():
    mock_session = AsyncMock()
    mock_maker = MagicMock()
    mock_maker.return_value.__aenter__ = AsyncMock(return_value=mock_session)
    mock_maker.return_value.__aexit__ = AsyncMock(return_value=None)

    consumer = build_user_created_consumer("postgresql://localhost/controlplane")

    with patch(
        "marketplace_service.infrastructure.user_created_consumer.get_session_maker",
        return_value=mock_maker,
    ):
        uid = uuid.uuid4()
        env = ControlPlaneEventEnvelope(
            event_type=USER_CREATED_V1,
            service="user-service",
            tenant_id=None,
            payload=UserCreatedEvent(
                user_id=uid,
                email="u@example.com",
                tenant_id=None,
            ).to_envelope_payload(),
        )
        await consumer.handle_message(
            key=None,
            value=env.model_dump_json().encode("utf-8"),
            headers={},
        )

    mock_session.execute.assert_not_awaited()


@pytest.mark.parametrize("legacy_setting", [None, "retired-transport"])
def test_consumer_uses_postgres_delivery(monkeypatch, legacy_setting):
    from controlplane_api.config import settings
    from controlplane_events.routing_consumer import RoutingControlPlaneConsumer
    monkeypatch.setattr(settings, "azure_service_bus_connection_string", legacy_setting)
    consumer = build_user_created_consumer("postgresql://fixture:fixture@localhost/fixture")
    assert isinstance(consumer, RoutingControlPlaneConsumer)
