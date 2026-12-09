"""user.created.v1 → marketplace_seller_profiles (verified).

API authorization for listings remains HTTP RBAC via acl-service (enforce_rbac_http).
Optional Casbin rules for marketplace objects can be added later via a dedicated event.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from controlplane_api.event_types import USER_CREATED_V1
from api.infrastructure.persistence.db_session import get_session_maker
from controlplane_db.models import MarketplaceSellerProfile
from controlplane_events.payloads.user_created import UserCreatedEvent

from controlplane_events.routing_consumer import RoutingControlPlaneConsumer
from controlplane_events.topics import CONTROLPLANE_EVENTS_V1

MARKETPLACE_USER_CREATED_GROUP = "marketplace-service-controlplane-events"


async def _set_tenant_guc(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    await session.execute(
        text("SELECT set_config('app.current_tenant_id', :tid, true)"),
        {"tid": str(tenant_id)},
    )


def build_user_created_consumer(database_url: str):
    async def on_user_created(_envelope, payload: UserCreatedEvent) -> None:
        tid = _envelope.tenant_id
        if tid is None:
            return
        maker = get_session_maker()
        async with maker() as session:
            await _set_tenant_guc(session, tid)
            now = datetime.now(timezone.utc)
            stmt = (
                pg_insert(MarketplaceSellerProfile)
                .values(
                    id=uuid.uuid4(),
                    tenant_id=tid,
                    user_id=payload.user_id,
                    status="verified",
                    verified_at=now,
                )
                .on_conflict_do_update(
                    index_elements=["tenant_id", "user_id"],
                    set_={
                        "status": "verified",
                        "verified_at": now,
                    },
                )
            )
            await session.execute(stmt)
            await session.commit()

    routes = {USER_CREATED_V1: (UserCreatedEvent, on_user_created)}
    return RoutingControlPlaneConsumer(
        database_url,
        [CONTROLPLANE_EVENTS_V1],
        MARKETPLACE_USER_CREATED_GROUP,
        routes,
        client_id="marketplace-service-user-events",
    )
