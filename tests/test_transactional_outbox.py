"""Transaction contracts use a staged session double, never a database server."""
import ast
import re
from copy import deepcopy
from contextlib import contextmanager
from pathlib import Path
import uuid
import pytest
from marketplace_service import outbox

T=uuid.UUID('00000000-0000-0000-0000-000000000001')
B=uuid.UUID('00000000-0000-0000-0000-000000000002')
U=uuid.UUID('00000000-0000-0000-0000-000000000003')


class Session:
    def __init__(self):
        self.committed={'state':{},'events':{}};self.staged=deepcopy(self.committed);self.fail=False
    async def run_sync(self,call):return call(self)
    def execute(self,statement,params):
        sql=str(statement)
        if 'pg_advisory_xact_lock' in sql:return None
        if sql.startswith('SELECT envelope'):
            from types import SimpleNamespace
            return SimpleNamespace(scalar_one_or_none=lambda:self.staged['events'].get(params['id']))
        assert 'INSERT INTO service_outbox' in sql
        if self.fail:raise RuntimeError('injected outbox refusal')
        self.staged['events'][params['id']]=deepcopy(params['envelope'])
    def commit(self):self.committed=deepcopy(self.staged)
    def rollback(self):self.staged=deepcopy(self.committed)


CASES=['listing', 'neutral_purchase']


def facts(case):
    if case=='listing':return 'listing.created.v1',dict(listing_id=str(B),tenant_id=str(T),seller_id=str(U),title='Fixture',type='agent')
    return 'purchase.completed.v1',dict(purchase_id=str(B),listing_id=str(B),buyer_id=str(U),tenant_id=str(T),license_key='fixture-only')


@pytest.mark.asyncio
@pytest.mark.parametrize('case',CASES)
@pytest.mark.parametrize('outcome',['commit','rollback','insert_failure','retry'])
async def test_business_and_event_transaction(case,outcome):
    session=Session();kind,payload=facts(case)
    session.staged['state'][B]={'tenant_id':T,'case':case}
    session.fail=outcome=='insert_failure'
    event=dict(tenant_id=T,business_id=B,event_type=kind,payload=payload)
    if session.fail:
        with pytest.raises(RuntimeError,match='outbox refusal'):await outbox.publish_in_session(session,**event)
        session.rollback()
    else:
        first=await outbox.publish_in_session(session,**event)
        assert not session.committed['state'] and not session.committed['events']
        if outcome=='rollback':session.rollback()
        else:
            session.commit()
            if outcome=='retry':
                assert await outbox.publish_in_session(session,**event)==first
                session.commit()
    if outcome in ('commit','retry'):
        assert len(session.committed['state'])==len(session.committed['events'])==1
        envelope=next(iter(session.committed['events'].values()))
        assert envelope['tenant_id']==str(T) and envelope['payload']==payload
    else:assert session.committed=={'state':{},'events':{}}


@pytest.mark.asyncio
async def test_identity_cannot_republish_changed_facts():
    session=Session();kind,payload=facts(CASES[0])
    await outbox.publish_in_session(session,tenant_id=T,business_id=B,event_type=kind,payload=payload)
    session.commit()
    with pytest.raises(ValueError,match='different facts'):
        await outbox.publish_in_session(session,tenant_id=T,business_id=B,event_type=kind,payload=dict(payload,unexpected=True))
    session.rollback()
    assert len(session.committed['events'])==1
    assert outbox.event_id(T,B,kind)!=outbox.event_id(U,B,kind)


def test_production_publication_is_explicit_and_bound():
    root=Path(outbox.__file__).parent
    calls=[]
    for path in root.rglob('*.py'):
        source=path.read_text();tree=ast.parse(source)
        assert 'PostgresEventPublisher' not in source
        assert not re.search(r'(?i)\b(?:insert\s+into|update|delete\s+from)\s+(?:[a-z_]+\.)?controlplane_events\b', source), path
        for node in ast.walk(tree):
            if isinstance(node,ast.Call):
                assert not (isinstance(node.func,ast.Attribute) and node.func.attr=='publish'),path
                if isinstance(node.func,ast.Name) and node.func.id=='publish_in_session':
                    assert isinstance(node.args[0],ast.Name) and node.args[0].id=='session',path
                    assert {'business_id','tenant_id','event_type','payload'} <= {kw.arg for kw in node.keywords},path
                    calls.append(path.name)
    assert sorted(calls)==['neutral_routes.py', 'routes.py']

async def invoke(case,session,monkeypatch):
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock
    from marketplace_service.interfaces.api import routes
    from marketplace_service import neutral_routes
    from marketplace_service.domain.dtos import ListingCreateBody,PurchaseListingBody
    listing=NS(id=B,seller_id=U,title='Fixture',listing_type='agent',price_type='free',listing_metadata={},accounting_quantity=None)
    async def create(*a,**kw):
        session.staged['state'][B]=dict(tenant_id=T)
        return listing
    async def neutral(*a,**kw):
        fresh=B not in session.staged['state']
        session.staged['state'][B]=dict(tenant_id=T)
        return fresh
    monkeypatch.setattr(routes,'SqlMarketplaceListingRepository',lambda s:NS(create=create,get=AsyncMock(return_value=listing)))
    monkeypatch.setattr(routes,'SqlMarketplacePurchaseRepository',lambda s:NS(get_completed_for_buyer=AsyncMock(return_value=None)))
    monkeypatch.setattr(neutral_routes,'SqlMarketplacePurchaseRepository',lambda s:NS(create_neutral=neutral))
    monkeypatch.setattr(routes,'enforce_rbac_http',AsyncMock(return_value=True))
    monkeypatch.setattr(routes,'_to_response',lambda r:r)
    binding=dict(purchase_id=str(B),license_key='fixture-only',accounting_ref='reference',quantity={'amount':1,'unit':'access'})
    owner=NS(journal=NS(read=AsyncMock(return_value={'mode':'internal'})),buy=AsyncMock(return_value=binding)) if case=='neutral_purchase' else None
    request=NS(app=NS(state=NS(accounting=owner)))
    actor=NS(sub=str(U),roles=[],groups=[])
    if case=='listing':return await routes.create_listing(request,ListingCreateBody(title='Fixture',listing_type='agent',price_type='free'),tenant_id=T,me=actor,session=session)
    return await routes.purchase_listing(request,B,tenant_id=T,me=actor,session=session,body=PurchaseListingBody())

@pytest.mark.asyncio
@pytest.mark.parametrize('case',CASES)
@pytest.mark.parametrize('outcome',['commit','rollback','insert_failure','retry'])
async def test_actual_callsite_uses_business_transaction(case,outcome,monkeypatch):
    session=Session();session.fail=outcome=='insert_failure'
    if session.fail:
        with pytest.raises(RuntimeError,match='outbox refusal'):await invoke(case,session,monkeypatch)
        session.rollback()
    else:
        await invoke(case,session,monkeypatch)
        assert not session.committed['state'] and not session.committed['events']
        if outcome=='rollback':session.rollback()
        else:
            session.commit()
            if outcome=='retry':
                await invoke(case,session,monkeypatch)
                session.commit()
    count=1 if outcome in ('commit','retry') else 0
    assert len(session.committed['state'])==len(session.committed['events'])==count
    if count:
        envelope=next(iter(session.committed['events'].values()))
        assert envelope['tenant_id']==str(T)
        from controlplane_events.contracts import validate_event_envelope
        from controlplane_events.envelope import ControlPlaneEventEnvelope
        validate_event_envelope(ControlPlaneEventEnvelope.model_validate(envelope))


@pytest.mark.asyncio
@pytest.mark.parametrize('status',[200,409])
async def test_request_error_rolls_back_state_and_outbox(monkeypatch,status):
    from unittest.mock import AsyncMock
    from starlette.requests import Request
    from starlette.responses import Response
    from marketplace_service import middleware
    session=Session()
    session.commit=AsyncMock(side_effect=session.commit)
    session.rollback=AsyncMock(side_effect=session.rollback)
    class Context:
        async def __aenter__(self):return session
        async def __aexit__(self,*args):return False
    monkeypatch.setattr(middleware,'get_session_maker',lambda:Context)
    monkeypatch.setattr(middleware,'set_current_tenant_id_guc',AsyncMock())
    async def handler(request):
        await invoke(CASES[0],session,monkeypatch)
        return Response(status_code=status)
    request=Request({'type':'http','headers':[(b'x-tenant-id',str(T).encode())]})
    await middleware.MarketplaceServiceDbMiddleware(None).dispatch(request,handler)
    assert len(session.committed['state'])==len(session.committed['events'])==(1 if status==200 else 0)
    assert session.commit.await_count==(1 if status==200 else 0)
    assert session.rollback.await_count==(0 if status==200 else 1)
