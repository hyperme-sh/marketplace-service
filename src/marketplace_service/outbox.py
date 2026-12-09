"""Owned domain events: the caller alone commits the state and outbox rows."""
import uuid
import json
from sqlalchemy import text, bindparam
from sqlalchemy.dialects.postgresql import JSONB
from controlplane_events.envelope import ControlPlaneEventEnvelope
from controlplane_events.contracts import validate_event_envelope

SERVICE = 'marketplace-service'


# Keep the existing dependency graph while writing the Events HTTP outbox format.
# Delivery remains the separate relay's responsibility.
def enqueue(session, envelope, *, event_id):
    validate_event_envelope(envelope)
    if envelope.tenant_id is None:
        raise ValueError('service outbox requires tenant scope')
    payload = envelope.model_dump(mode='json')
    body = json.dumps({'event_id': str(event_id), 'envelope': payload}, separators=(',', ':')).encode()
    if len(body) > 256 * 1024:
        raise ValueError('event delivery exceeds the receiver body limit')
    statement = text('INSERT INTO service_outbox(id, tenant_id, envelope) VALUES (:id, :tenant, :envelope)').bindparams(bindparam('envelope', type_=JSONB))
    session.execute(statement, {'id': event_id, 'tenant': envelope.tenant_id, 'envelope': payload})


def event_id(tenant_id, business_id, event_type):
    return uuid.uuid5(uuid.NAMESPACE_URL,f'{SERVICE}:{tenant_id}:{business_id}:{event_type}')


def enqueue_in_session(session, *, tenant_id, business_id, event_type, payload):
    identifier=event_id(tenant_id,business_id,event_type)
    envelope=ControlPlaneEventEnvelope(service=SERVICE,tenant_id=tenant_id,event_type=event_type,
        correlation_id=str(business_id),payload=payload)
    # Serialize duplicate attempts without committing the caller's transaction.
    lock=int.from_bytes(identifier.bytes[:8],'big',signed=True)
    session.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':lock})
    previous=session.execute(text('SELECT envelope FROM service_outbox WHERE id=:id AND tenant_id=:tenant'),
        {'id':identifier,'tenant':tenant_id}).scalar_one_or_none()
    if previous is not None:
        prior=ControlPlaneEventEnvelope.model_validate(previous)
        if prior.model_dump(exclude={'occurred_at'}) != envelope.model_dump(exclude={'occurred_at'}):
            raise ValueError('Event identity reused with different facts')
    else:
        enqueue(session,envelope,event_id=identifier)
    return identifier


async def publish_in_session(session, **event):
    return await session.run_sync(lambda sync:enqueue_in_session(sync,**event))
