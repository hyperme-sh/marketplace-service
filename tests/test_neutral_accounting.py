"""Deterministic purchase contracts; no database or remote owner is started."""
import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import pytest
from fastapi import HTTPException
from controlplane_accounting import Scope, Mutation, Quantity, AccountingError
from controlplane_accounting.backends import InternalBackend, NoneBackend
from marketplace_service.accounting import PurchaseAccounting
from marketplace_service.interfaces.api.routes import restricted_access, _validate_pricing
from marketplace_service.domain.dtos import ListingCreateBody, PurchaseListingBody

S=Scope('tenant-a','buyer-a')


class Repository:
    def __init__(self):self.rows={};self.lock=asyncio.Lock()
    @asynccontextmanager
    async def transaction(self,scope):
        async with self.lock:
            state=deepcopy(self.rows.get(scope,{}))
            yield state
            self.rows[scope]=state


class Journal:
    def __init__(self):self.rows={};self.lock=asyncio.Lock()
    async def create(self,scope,key,initial):
        async with self.lock:return deepcopy(self.rows.setdefault((scope,key),deepcopy(initial)))
    async def read(self,scope,key):
        try:return deepcopy(self.rows[scope,key])
        except KeyError:raise AccountingError('not_found') from None
    async def transition(self,scope,key,expected,update,**kwargs):
        async with self.lock:
            row=self.rows[scope,key]
            if row['stage']==expected and (kwargs.get('expected_attempt') is None or row.get('attempt',0)==kwargs['expected_attempt']):row.update(deepcopy(update))
            return deepcopy(row)


async def owner(cls=InternalBackend):
    backend=cls(Repository(),authorize=lambda s,o:s==S,units=('access','tokens'))
    await backend.grant(Mutation(S,'grant'),Quantity(100,'access'))
    return PurchaseAccounting(backend,Journal(),mode='none' if cls is NoneBackend else 'internal')


@pytest.mark.asyncio
@pytest.mark.parametrize('cls',[InternalBackend,NoneBackend])
@pytest.mark.parametrize('price_type',['one_time','subscription','free','usage'])
async def test_duplicate_purchase_has_one_commit_and_stable_license(cls,price_type):
    service=await owner(cls); listing=uuid.uuid4();quantity=Quantity(1,'access')
    first,second=await asyncio.gather(service.buy(S,listing,quantity,price_type),service.buy(S,listing,quantity,price_type))
    assert first==second
    assert (await service.backend.balance(S,'access')).consumed.amount==1
    assert await service.authorize(S,listing)==first
    with pytest.raises(AccountingError,match='conflict'):
        await service.buy(S,listing,Quantity(2,'access'),price_type)


@pytest.mark.asyncio
async def test_interrupted_commit_recovers_without_duplicate_purchase(monkeypatch):
    service=await owner();listing=uuid.uuid4();original=service.backend.commit
    async def lost_response(*args):
        await original(*args)
        raise AccountingError('unavailable')
    monkeypatch.setattr(service.backend,'commit',lost_response)
    with pytest.raises(AccountingError,match='unavailable'):await service.buy(S,listing,Quantity(1,'access'),'one_time')
    assert (await service.journal.read(S,listing))['stage']=='reserved'
    monkeypatch.setattr(service.backend,'commit',original)
    replica=PurchaseAccounting(service.backend,service.journal,mode=service.mode)
    result=await replica.buy(S,listing,Quantity(1,'access'),'one_time')
    assert result['stage']=='complete'
    assert (await replica.backend.balance(S,'access')).consumed.amount==1


@pytest.mark.asyncio
async def test_entitlement_is_exact_buyer_listing_tenant_and_not_expired(monkeypatch):
    service=await owner();listing=uuid.uuid4()
    await service.buy(S,listing,Quantity(1,'access'),'one_time')
    for scope,key in ((Scope('tenant-b','buyer-a'),listing),(Scope('tenant-a','buyer-b'),listing),(S,uuid.uuid4())):
        with pytest.raises(AccountingError,match='not_found'):await service.authorize(scope,key)
    entitlement=await service.backend.entitlement(S,service.resource(listing))
    async def expired(*args):return replace(entitlement,expires_at=0)
    monkeypatch.setattr(service.backend,'entitlement',expired)
    with pytest.raises(AccountingError,match='forbidden'):await service.authorize(S,listing)


@pytest.mark.asyncio
async def test_usage_unit_and_independent_identifier_replay():
    service=await owner();listing=uuid.uuid4()
    await service.buy(S,listing,Quantity(1,'access'),'usage')
    key=uuid.uuid4()
    with pytest.raises(AccountingError,match='invalid_request'):
        await service.usage(S,listing,Quantity(1,'tokens'),key)
    first=await service.usage(S,listing,Quantity(1,'access'),key)
    assert await service.usage(S,listing,Quantity(1,'access'),key)==first
    assert len(await service.backend.usage(S))==1


@pytest.mark.asyncio
async def test_restricted_attribute_is_server_selected_and_preserves_abac(monkeypatch):
    from marketplace_service.interfaces.api import routes
    check=AsyncMock(return_value=False);monkeypatch.setattr(routes,'enforce_acl_http',check)
    listing=SimpleNamespace(required_attribute='operator',listing_metadata={'requires_military':True})
    request=SimpleNamespace(headers={'X-ACL-Extra':'attacker-choice'})
    with pytest.raises(HTTPException) as denied:
        await restricted_access(request,listing,SimpleNamespace(sub='buyer'))
    assert denied.value.status_code==403
    assert check.call_args.kwargs['extra']=='operator'
    check.return_value=True
    await restricted_access(request,listing,SimpleNamespace(sub='buyer'))
    listing.required_attribute=None
    await restricted_access(request,listing,SimpleNamespace(sub='buyer'))
    assert check.call_args.kwargs['extra']=='military'


def test_subscription_transition_is_explicit_and_no_core_price_is_needed():
    body=ListingCreateBody(title='Example',listing_type='agent',price_type='subscription')
    _validate_pricing(body)


@pytest.mark.asyncio
async def test_listing_unit_mismatch_is_rejected_before_backend(monkeypatch):
    from marketplace_service.neutral_routes import buy
    service=SimpleNamespace(buy=AsyncMock())
    listing=SimpleNamespace(accounting_quantity={'amount':1,'unit':'access'},id=uuid.uuid4(),price_type='one_time')
    with pytest.raises(HTTPException) as mismatch:
        await buy(service,listing,PurchaseListingBody(quantity={'amount':1,'unit':'tokens'}),uuid.uuid4(),uuid.uuid4(),None)
    assert mismatch.value.status_code==409
    service.buy.assert_not_awaited()


@pytest.mark.asyncio
async def test_expired_unreserved_quote_can_recover_after_funding():
    import time
    service=await owner();listing=uuid.uuid4();quantity=Quantity(101,'access')
    now=int(time.time());service.backend.clock=lambda:now
    with pytest.raises(AccountingError,match='quota_exceeded'):
        await service.buy(S,listing,quantity,'one_time')
    service.backend.clock=lambda:now+301
    await service.backend.grant(Mutation(S,'more-funding'),Quantity(10,'access'))
    first,second=await asyncio.gather(service.buy(S,listing,quantity,'one_time'),service.buy(S,listing,quantity,'one_time'))
    assert first==second and first['attempt']==1
    assert (await service.backend.balance(S,'access')).consumed.amount==101


@pytest.mark.asyncio
async def test_organization_members_share_quota_without_sharing_purchase_references():
    from controlplane_accounting import organization_scope
    tenant, org = str(uuid.uuid4()), str(uuid.uuid4())
    quota = organization_scope(tenant, org)
    raw=InternalBackend(Repository(),authorize=lambda s,o:True,units=('access',))
    base=PurchaseAccounting(raw,Journal(),mode='internal')
    await raw.grant(Mutation(quota,'grant'),Quantity(10,'access'))
    listing=uuid.uuid4();refs=[];licenses=[]
    for actor in ('first','second'):
        scope=Scope(tenant,actor);bound=base.for_organization(scope,org,listing)
        row=await bound.buy(scope,listing,Quantity(1,'access'),'one_time')
        refs.append(row['accounting_ref']);licenses.append(row['license_key'])
        assert row['organization_id']==org and row['mode']=='org:internal'
        assert await bound.authorize(scope,listing)==row
        with pytest.raises(AccountingError,match='conflict'):
            await base.authorize(scope,listing)
        with pytest.raises(AccountingError,match='conflict'):
            await base.for_organization(scope,str(uuid.uuid4()),listing).authorize(scope,listing)
        assert (await raw.balance(scope,'access')).consumed.amount==0
    assert len(set(refs))==len(set(licenses))==2
    assert (await raw.balance(quota,'access')).consumed.amount==2
    # Historical actor purchases remain valid without a new organization field.
    actor=Scope(tenant,'historical')
    await raw.grant(Mutation(actor,'grant'),Quantity(2,'access'))
    await base.buy(actor,listing,Quantity(1,'access'),'one_time')
    base.journal.rows[actor,listing].pop('organization_id')
    assert (await base.authorize(actor,listing))['mode']=='internal'


@pytest.mark.asyncio
async def test_organization_purchase_rejects_old_peer_before_reserving():
    from controlplane_accounting import Capabilities, organization_scope
    tenant,org=str(uuid.uuid4()),str(uuid.uuid4());scope=Scope(tenant,'buyer')
    raw=SimpleNamespace(capabilities=AsyncMock(return_value=Capabilities(organization_scope(tenant,org),('access',),
        ('quote','reserve','commit','entitlement','record_usage'))),quote=AsyncMock(),reserve=AsyncMock())
    base=PurchaseAccounting(raw,Journal(),mode='http');listing=uuid.uuid4()
    with pytest.raises(AccountingError,match='unsupported'):
        await base.for_organization(scope,org,listing).buy(scope,listing,Quantity(1,'access'),'one_time')
    raw.quote.assert_not_awaited();raw.reserve.assert_not_awaited()
