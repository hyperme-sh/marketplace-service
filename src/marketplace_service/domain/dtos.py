"""API DTOs for marketplace routes."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from spanopticon_models.http_common import Page


class AccountingQuantity(BaseModel):
    amount: int = Field(..., strict=True, ge=1, le=2**63-1)
    unit: str = Field(..., pattern=r'^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$')


class ListingCreateBody(BaseModel):
    required_attribute: str | None = Field(default=None, min_length=1, max_length=128)
    accounting_quantity: AccountingQuantity | None = None
    title: str = Field(..., min_length=1, max_length=512)
    description: str = Field(default="", max_length=32768)
    listing_type: str = Field(..., min_length=1, max_length=32)
    price_type: str = Field(..., min_length=1, max_length=32)
    price_amount: int | None = Field(default=None, ge=0)
    metadata: dict[str, Any] = Field(default_factory=dict)
    is_public: bool = False


class ListingUpdateBody(BaseModel):
    required_attribute: str | None = Field(default=None, min_length=1, max_length=128)
    title: str | None = Field(default=None, min_length=1, max_length=512)
    description: str | None = Field(default=None, max_length=32768)
    metadata: dict[str, Any] | None = None
    is_public: bool | None = None


class ListingResponse(BaseModel):
    required_attribute: str | None = None
    accounting_quantity: AccountingQuantity | None = None
    id: uuid.UUID
    tenant_id: uuid.UUID
    seller_id: uuid.UUID
    title: str
    description: str
    listing_type: str
    price_type: str
    price_amount: int | None
    metadata: dict[str, Any]
    is_public: bool


class PurchaseListingBody(BaseModel):
    """POST body for `/listings/{id}/purchase`."""

    model_config = ConfigDict(extra="forbid")
    quantity: AccountingQuantity | None = None


class RecordListingUsageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit: str = Field(min_length=1, max_length=128)
    quantity: int = Field(strict=True, ge=1, le=1_000_000_000)
    identifier: uuid.UUID


class ListingUsageResponse(BaseModel):
    listing_id: uuid.UUID
    purchase_id: uuid.UUID
    accounting_ref: str
    status: str
    quantity: int
    identifier: uuid.UUID


class PurchaseResponse(BaseModel):
    accounting_ref: str | None = None
    quantity: AccountingQuantity | None = None
    id: uuid.UUID
    listing_id: uuid.UUID
    buyer_id: uuid.UUID
    tenant_id: uuid.UUID
    status: str
    license_key: str | None


class ListingListPage(Page[ListingResponse]):
    """Paginated marketplace listings."""

    pass
