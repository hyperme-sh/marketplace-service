"""Async SQLAlchemy repositories for marketplace tables."""

from __future__ import annotations

import uuid
import json
from datetime import datetime, timezone

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from controlplane_db.models import MarketplaceListing, MarketplacePurchase
from marketplace_service.domain.dtos import ListingCreateBody, ListingUpdateBody


def new_listing_id():
    return uuid.uuid4()


class SqlMarketplaceListingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def _accounting_fields(self, row):
        if row is None: return None
        values=(await self._s.execute(text('SELECT required_attribute, accounting_quantity FROM marketplace_listings WHERE tenant_id=:tenant AND id=:id'),{'tenant':row.tenant_id,'id':row.id})).mappings().one()
        row.required_attribute=values['required_attribute'];row.accounting_quantity=values['accounting_quantity']
        return row

    async def create(
        self,
        tenant_id: uuid.UUID,
        seller_id: uuid.UUID,
        body: ListingCreateBody,
    ) -> MarketplaceListing:
        row = MarketplaceListing(
            id=new_listing_id(),
            tenant_id=tenant_id,
            seller_id=seller_id,
            title=body.title,
            description=body.description,
            listing_type=body.listing_type,
            price_type=body.price_type,
            price_amount=body.price_amount,
            listing_metadata=body.metadata,
            is_public=body.is_public,
        )
        self._s.add(row)
        await self._s.flush()
        await self._s.refresh(row)
        await self._s.execute(text('UPDATE marketplace_listings SET required_attribute=:attribute,accounting_quantity=CAST(:quantity AS jsonb) WHERE tenant_id=:tenant AND id=:id'),
            {'attribute':body.required_attribute or ('military' if body.metadata.get('requires_military') else None),
             'quantity':json.dumps(body.accounting_quantity.model_dump() if body.accounting_quantity else {'amount':1,'unit':'access'}), 'tenant':tenant_id,'id':row.id})
        return await self._accounting_fields(row)

    async def list_for_tenant(
        self,
        tenant_id: uuid.UUID,
        *,
        public_only: bool = False,
        listing_type: str | None = None,
        seller_id_eq: uuid.UUID | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[MarketplaceListing], int]:
        conds = [MarketplaceListing.tenant_id == tenant_id]
        if public_only:
            conds.append(MarketplaceListing.is_public.is_(True))
        if listing_type is not None:
            conds.append(MarketplaceListing.listing_type == listing_type)
        if seller_id_eq is not None:
            conds.append(MarketplaceListing.seller_id == seller_id_eq)
        total = (
            await self._s.execute(select(func.count()).select_from(MarketplaceListing).where(*conds))
        ).scalar_one()
        q = (
            select(MarketplaceListing)
            .where(*conds)
            .order_by(MarketplaceListing.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        res = await self._s.execute(q)
        return [await self._accounting_fields(row) for row in res.scalars().all()], int(total)

    async def get(self, tenant_id: uuid.UUID, listing_id: uuid.UUID) -> MarketplaceListing | None:
        res = await self._s.execute(
            select(MarketplaceListing).where(
                MarketplaceListing.tenant_id == tenant_id,
                MarketplaceListing.id == listing_id,
            )
        )
        return await self._accounting_fields(res.scalar_one_or_none())

    async def update(
        self,
        tenant_id: uuid.UUID,
        listing_id: uuid.UUID,
        body: ListingUpdateBody,
    ) -> MarketplaceListing | None:
        row = await self.get(tenant_id, listing_id)
        if row is None:
            return None
        if body.title is not None:
            row.title = body.title
        if body.description is not None:
            row.description = body.description
        if body.metadata is not None:
            row.listing_metadata = body.metadata
        if body.is_public is not None:
            row.is_public = body.is_public
        attribute = body.required_attribute if 'required_attribute' in body.model_fields_set else row.required_attribute
        row.updated_at = datetime.now(timezone.utc)
        await self._s.flush()
        # The compatibility trigger supports old metadata writers. A new writer
        # retains the explicit attribute unless the PATCH explicitly changes it.
        await self._s.execute(text('UPDATE marketplace_listings SET required_attribute=:attribute WHERE tenant_id=:tenant AND id=:id'), {'attribute':attribute,'tenant':tenant_id,'id':listing_id})
        await self._s.refresh(row)
        return await self._accounting_fields(row)

    async def delete(self, tenant_id: uuid.UUID, listing_id: uuid.UUID) -> bool:
        row = await self.get(tenant_id, listing_id)
        if row is None:
            return False
        await self._s.execute(
            delete(MarketplaceListing).where(
                MarketplaceListing.tenant_id == tenant_id,
                MarketplaceListing.id == listing_id,
            )
        )
        await self._s.flush()
        return True


class SqlMarketplacePurchaseRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._s = session

    async def _checked_attribute(self, tenant_id, listing_id, buyer_id, attribute):
        # Only the server's checked listing value is passed here, never a buyer header.
        await self._s.execute(text("SELECT set_config('app.marketplace_attribute_checked', :value, true)"),
            {'value':json.dumps({'tenant':str(tenant_id),'listing':str(listing_id),
                'buyer':str(buyer_id),'attribute':attribute})})

    async def get_completed_for_buyer(
        self,
        tenant_id: uuid.UUID,
        listing_id: uuid.UUID,
        buyer_id: uuid.UUID,
    ) -> MarketplacePurchase | None:
        res = await self._s.execute(
            select(MarketplacePurchase)
            .where(
                MarketplacePurchase.tenant_id == tenant_id,
                MarketplacePurchase.listing_id == listing_id,
                MarketplacePurchase.buyer_id == buyer_id,
                MarketplacePurchase.status == "completed",
            )
            .order_by(MarketplacePurchase.created_at.desc())
        )
        row=res.scalars().first()
        if row is not None:
            fields=(await self._s.execute(text('SELECT accounting_ref,accounting_quantity,accounting_backend,accounting_expires_at FROM marketplace_purchases WHERE id=:id AND tenant_id=:tenant AND buyer_id=:buyer'),{'id':row.id,'tenant':tenant_id,'buyer':buyer_id})).mappings().one()
            for key,value in fields.items():setattr(row,key,value)
        return row

    async def create_neutral(self, tenant_id, listing_id, buyer_id, binding, *, checked_attribute=None):
        await self._checked_attribute(tenant_id,listing_id,buyer_id,checked_attribute)
        from sqlalchemy.dialects.postgresql import insert
        identifier=uuid.UUID(binding['purchase_id'])
        result=await self._s.execute(insert(MarketplacePurchase).values(id=identifier,tenant_id=tenant_id,
            listing_id=listing_id,buyer_id=buyer_id,status='completed',license_key=binding['license_key'])
            .on_conflict_do_nothing(index_elements=['id']).returning(MarketplacePurchase.id))
        created=result.scalar_one_or_none() is not None
        await self._s.execute(text('UPDATE marketplace_purchases SET accounting_ref=:ref,accounting_quantity=CAST(:quantity AS jsonb),accounting_backend=:mode,accounting_expires_at=:expires WHERE id=:id AND tenant_id=:tenant AND buyer_id=:buyer'),
            {'ref':binding['accounting_ref'],'quantity':json.dumps(binding['quantity']),'mode':binding['mode'],'expires':binding['expires_at'],'id':identifier,'tenant':tenant_id,'buyer':buyer_id})
        return created
