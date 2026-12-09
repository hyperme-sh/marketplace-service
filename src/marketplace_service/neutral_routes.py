"""Neutral HTTP response projections and legacy row preservation."""
import uuid
from fastapi import HTTPException
from controlplane_accounting import Scope, Quantity, AccountingError
from controlplane_api.event_types import PURCHASE_COMPLETED_V1
from controlplane_events.payloads import PurchaseCompletedEvent
from marketplace_service.outbox import publish_in_session
from marketplace_service.domain.dtos import PurchaseResponse, ListingUsageResponse
from marketplace_service.infrastructure.persistence.repos import SqlMarketplacePurchaseRepository


async def buy(owner, listing, body, tenant_id, buyer, session):
    values=getattr(listing,'accounting_quantity',None) or {'amount':1,'unit':'access'}
    quantity=Quantity(**values)
    if body.quantity is not None and body.quantity.model_dump()!=values:
        raise HTTPException(409,'Quantity differs from the listing terms')
    try:row=await owner.buy(Scope(str(tenant_id),str(buyer)),listing.id,quantity,listing.price_type)
    except AccountingError as exc:raise HTTPException(exc.status_code,'Accounting '+exc.code) from None
    created=await SqlMarketplacePurchaseRepository(session).create_neutral(tenant_id,listing.id,buyer,row,checked_attribute=getattr(listing,"required_attribute",None))
    if created:
        await publish_in_session(session,business_id=row['purchase_id'],tenant_id=tenant_id,event_type=PURCHASE_COMPLETED_V1,
            payload=PurchaseCompletedEvent(purchase_id=uuid.UUID(row['purchase_id']),
                listing_id=listing.id,buyer_id=buyer,tenant_id=tenant_id,license_key=row['license_key']).to_envelope_payload())
    return PurchaseResponse(id=uuid.UUID(row['purchase_id']),listing_id=listing.id,buyer_id=buyer,
        tenant_id=tenant_id,status='completed',license_key=row['license_key'],accounting_ref=row['accounting_ref'],quantity=row['quantity'])


async def record_usage(owner, listing, body, tenant_id, buyer):
    identifier = body.identifier
    try:
        scope=Scope(str(tenant_id),str(buyer))
        result=await owner.usage(scope,listing.id,Quantity(body.quantity,body.unit),identifier)
    except (ValueError,AccountingError) as exc:
        raise HTTPException(getattr(exc,'status_code',400),'Accounting '+getattr(exc,'code','invalid_request')) from None
    return ListingUsageResponse(listing_id=listing.id,purchase_id=owner.purchase_id(scope,listing.id),
        accounting_ref=result.usage_id,status='recorded',quantity=result.quantity.amount,identifier=str(identifier))
