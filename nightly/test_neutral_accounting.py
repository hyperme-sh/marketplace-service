"""Installed list/buy/access matrix, configured exclusively by scheduled Infra."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import uuid
import pytest
from controlplane_accounting import AccountingError,Scope

pytestmark=[pytest.mark.integration,pytest.mark.asyncio]


@pytest.fixture(params=['internal','none','http'])
async def owner(request,monkeypatch):
    path=Path(os.environ['MARKETPLACE_ACCOUNTING_FIXTURE_SCRIPT'])
    sys.path.insert(0,str(path.parent))
    spec=importlib.util.spec_from_file_location('infra_marketplace_fixture',path)
    fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
    fixture.environment(os.environ)
    subprocess.run([sys.executable,str(path),'reset-case'],check=True,timeout=90)
    try:
        async with fixture.runtime(request.param,monkeypatch) as runtime:yield runtime
    finally:
        subprocess.run([sys.executable,str(path),'reset-case'],check=True,timeout=90)
        sys.path.remove(str(path.parent))


async def listing(owner,price_type='one_time'):
    result=await owner.client.post('/api/v1/marketplace/listings',headers=owner.headers,
        json={'title':'Declared accounting listing','listing_type':'agent','price_type':price_type,
              'accounting_quantity':{'amount':1,'unit':'access'},'is_public':True})
    assert result.status_code==201,result.text
    assert result.json()['id']==owner.config['listing_id']
    return '/api/v1/marketplace/listings/'+result.json()['id']


async def test_list_buy_access_and_replay(owner):
    url=await listing(owner)
    visible=await owner.client.get('/api/v1/marketplace/listings',headers=owner.headers)
    assert visible.status_code==200,visible.text
    first=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert first.status_code==201,first.text
    again=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert again.status_code==201 and again.json()==first.json()
    access=await owner.client.get(url+'/access',headers=owner.headers)
    assert access.status_code==200 and access.json()['allowed'],access.text
    balance=await owner.owner.backend.balance(Scope(owner.config['tenant_id'],owner.config['renter_id']),'access')
    assert balance.consumed.amount==1 and balance.reserved.amount==0


async def test_interrupted_commit_reconciles_purchase(owner,monkeypatch):
    url=await listing(owner);original=owner.owner.backend.commit
    async def lost(*args):
        await original(*args)
        raise AccountingError('unavailable')
    monkeypatch.setattr(owner.owner.backend,'commit',lost)
    first=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert first.status_code==503,first.text
    monkeypatch.setattr(owner.owner.backend,'commit',original)
    from marketplace_service.accounting import PurchaseAccounting
    from marketplace_service.infrastructure.persistence.accounting_journal import PostgresJournal
    prior=owner.owner
    owner.app.state.accounting=PurchaseAccounting(prior.backend,PostgresJournal(prior.journal.dsn),mode=prior.mode)
    again=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert again.status_code==201,again.text
    access=await owner.client.get(url+'/access',headers=owner.headers)
    assert access.status_code==200,access.text
    balance=await owner.owner.backend.balance(Scope(owner.config['tenant_id'],owner.config['renter_id']),'access')
    assert balance.consumed.amount==1


async def test_cross_tenant_and_required_attribute_denial(owner,monkeypatch):
    url=await listing(owner)
    other={'X-Tenant-ID':owner.config['other_tenant_id'],'Authorization':'Bearer '+owner.config['other_renter_id']}
    denied=await owner.client.post(url+'/purchase',headers=other,json={})
    assert denied.status_code==404,denied.text
    changed=await owner.client.patch(url,headers=owner.headers,json={'required_attribute':'operator'})
    assert changed.status_code==200,changed.text
    patched=await owner.client.patch(url,headers=owner.headers,json={'metadata':{'description':'retains restriction'}})
    assert patched.status_code==200 and patched.json()['required_attribute']=='operator',patched.text
    denied=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert denied.status_code==403,denied.text
    # An old writer has no server-selected attribute context and must fail
    # inside the database before it can expose a license or completion event.
    import psycopg
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        async with await psycopg.AsyncConnection.connect(owner.owner.journal.dsn) as conn:
            await conn.execute("SELECT set_config('app.current_tenant_id',%s,true)",(owner.config['tenant_id'],))
            await conn.execute("INSERT INTO marketplace_purchases (id,tenant_id,listing_id,buyer_id,status,license_key) VALUES (%s,%s,%s,%s,'completed','old-writer-denied')",
                (owner.config['request_id'],owner.config['tenant_id'],owner.config['listing_id'],owner.config['renter_id']))
    from unittest.mock import AsyncMock
    from marketplace_service.interfaces.api import routes
    monkeypatch.setattr(routes,'enforce_acl_http',AsyncMock(return_value=True))
    allowed=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert allowed.status_code==201,allowed.text


async def test_meter_replay_and_unit_mismatch(owner):
    url=await listing(owner,'usage')
    purchase=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert purchase.status_code==201,purchase.text
    usage={'quantity':1,'unit':'access','identifier':owner.config['request_id']}
    first=await owner.client.post(url+'/usage',headers=owner.headers,json=usage)
    assert first.status_code==201,first.text
    again=await owner.client.post(url+'/usage',headers=owner.headers,json=usage)
    assert again.status_code==201 and again.json()==first.json()
    wrong=await owner.client.post(url+'/usage',headers=owner.headers,json=dict(usage,unit='tokens'))
    assert wrong.status_code==400,wrong.text


@pytest.fixture
def outbox_database():
    import json
    from sqlalchemy import create_engine
    path=Path(os.environ['MARKETPLACE_ACCOUNTING_FIXTURE_SCRIPT'])
    spec=importlib.util.spec_from_file_location('infra_outbox_fixture',path)
    fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
    fixture.environment(os.environ)
    subprocess.run([sys.executable,str(path),'reset-case'],check=True,timeout=90)
    directory=Path(os.environ['MARKETPLACE_ACCOUNTING_FIXTURE_DIR'])
    engine=create_engine((directory/'owner-url').read_text().strip())
    config=json.loads(Path(os.environ['MARKETPLACE_ACCOUNTING_SCOPES']).read_text())
    try:yield engine,config
    finally:
        engine.dispose()
        subprocess.run([sys.executable,str(path),'reset-case'],check=True,timeout=90)


def outbox_business(session,config,kind):
    from decimal import Decimal
    tenant=uuid.UUID(config['tenant_id']);actor=uuid.UUID(config['renter_id'])
    from controlplane_db.models import MarketplaceListing,MarketplacePurchase
    from controlplane_events.payloads import ListingCreatedEvent,PurchaseCompletedEvent
    listing=uuid.UUID(config['listing_id']);purchase=uuid.UUID(config['request_id'])
    session.add(MarketplaceListing(id=listing,tenant_id=tenant,seller_id=actor,title='Fixture',description='',listing_type='agent',price_type='free',listing_metadata={},is_public=True))
    session.flush()
    if kind=='listing':
        payload=ListingCreatedEvent(listing_id=listing,tenant_id=tenant,seller_id=actor,title='Fixture',type='agent').to_envelope_payload()
        return MarketplaceListing,listing,'listing.created.v1',payload
    session.add(MarketplacePurchase(id=purchase,tenant_id=tenant,listing_id=listing,buyer_id=actor,status='completed',license_key='fixture-only'))
    payload=PurchaseCompletedEvent(purchase_id=purchase,listing_id=listing,buyer_id=actor,tenant_id=tenant,license_key='fixture-only').to_envelope_payload()
    return MarketplacePurchase,purchase,'purchase.completed.v1',payload


def outbox_case(kind,outcome):
    async def case(outbox_database,monkeypatch):
        from sqlalchemy import text,select,func
        from sqlalchemy.orm import Session
        from sqlalchemy.exc import DBAPIError
        from marketplace_service import outbox
        engine,config=outbox_database;tenant=uuid.UUID(config['tenant_id'])
        def scoped(session):session.execute(text("SELECT set_config('app.current_tenant_id',:tenant,true)"),{'tenant':str(tenant)})
        with Session(engine) as session:
            scoped(session)
            model,identifier,event_type,payload=outbox_business(session,config,kind)
            session.flush()
            if outcome=='insert_failure':
                def refused(sync,envelope,*,event_id):
                    sync.execute(text("INSERT INTO service_outbox(id,tenant_id,envelope) VALUES (:id,NULL,'{}'::jsonb)"),{'id':event_id})
                monkeypatch.setattr(outbox,'enqueue',refused)
                with pytest.raises(DBAPIError):
                    outbox.enqueue_in_session(session,tenant_id=tenant,business_id=identifier,event_type=event_type,payload=payload)
                session.rollback()
            else:
                first=outbox.enqueue_in_session(session,tenant_id=tenant,business_id=identifier,event_type=event_type,payload=payload)
                if outcome=='rollback':session.rollback()
                else:session.commit()
                if outcome=='retry':
                    scoped(session)
                    assert outbox.enqueue_in_session(session,tenant_id=tenant,business_id=identifier,event_type=event_type,payload=payload)==first
                    session.commit()
        with Session(engine) as session:
            scoped(session)
            count=1 if outcome in ('commit','retry') else 0
            assert session.scalar(select(func.count()).select_from(model).where(model.tenant_id==tenant))==count
            assert session.scalar(text('SELECT count(*) FROM service_outbox'))==count
            if count:
                stored=session.scalar(text('SELECT envelope FROM service_outbox'))
                assert stored['tenant_id']==str(tenant) and stored['payload']==payload
    return case


for _producer in ['listing', 'neutral_purchase']:
    for _outcome in ('commit','rollback','insert_failure','retry'):
        globals()[f'test_outbox_{_producer}_{_outcome}']=outbox_case(_producer,_outcome)


async def test_organization_members_keep_private_purchase_references(owner):
    from controlplane_accounting import organization_scope
    url=await listing(owner);owner.enable_organization()
    first=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert first.status_code==201,first.text
    member_headers=dict(owner.headers,Authorization='Bearer '+owner.config['member_id'])
    member=await owner.client.post(url+'/purchase',headers=member_headers,json={})
    assert member.status_code==201,member.text
    assert first.json()['accounting_ref']!=member.json()['accounting_ref']
    assert first.json()['license_key']!=member.json()['license_key']
    for headers,result in ((owner.headers,first),(member_headers,member)):
        access=await owner.client.get(url+'/access',headers=headers)
        assert access.status_code==200,access.text
        assert access.json()['accounting_ref']==result.json()['accounting_ref']
    quota=organization_scope(owner.config['tenant_id'],owner.config['organization_id'])
    assert (await owner.owner.backend.balance(quota,'access')).consumed.amount==2
    personal=Scope(owner.config['tenant_id'],owner.config['renter_id'])
    assert (await owner.owner.backend.balance(personal,'access')).consumed.amount==0


async def test_organization_switch_and_revocation_refuse_access(owner):
    url=await listing(owner);owner.enable_organization()
    first=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert first.status_code==201,first.text
    owner.authority.organization_id=owner.config['other_organization_id']
    changed=await owner.client.get(url+'/access',headers=owner.headers)
    assert changed.status_code==403,changed.text
    owner.authority.organization_id=owner.config['organization_id'];owner.authority.allowed=False
    revoked=await owner.client.get(url+'/access',headers=owner.headers)
    assert revoked.status_code==403,revoked.text
    replay=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert replay.status_code==403,replay.text


async def test_historical_actor_purchase_keeps_original_quota(owner):
    url=await listing(owner)
    first=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert first.status_code==201,first.text
    owner.enable_organization()
    replay=await owner.client.post(url+'/purchase',headers=owner.headers,json={})
    assert replay.status_code==201 and replay.json()==first.json()
    from controlplane_accounting import organization_scope
    quota=organization_scope(owner.config['tenant_id'],owner.config['organization_id'])
    assert (await owner.owner.backend.balance(quota,'access')).consumed.amount==0
    assert (await owner.owner.backend.balance(Scope(owner.config['tenant_id'],owner.config['renter_id']),'access')).consumed.amount==1
