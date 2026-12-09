import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from marketplace_service import accounting_runtime as runtime

@pytest.mark.asyncio
async def test_org_binding_requires_fresh_authority_and_preserves_historical_scope(monkeypatch):
    from controlplane_accounting import AccountingError, Scope
    from marketplace_service import organization_authority
    scope = Scope(str(uuid.uuid4()), str(uuid.uuid4()))
    org = uuid.uuid4()
    fresh = AsyncMock(return_value=SimpleNamespace(organization_id=org))
    monkeypatch.setattr(organization_authority, 'billing_context', fresh)
    monkeypatch.setenv('USER_SCOPED_AUTHORITY_REQUIRED', '1')
    read = AsyncMock(side_effect=AccountingError('not_found'))
    owner = SimpleNamespace(journal=SimpleNamespace(read=read), for_organization=lambda s,o,k: (s,o))
    request = SimpleNamespace(headers={'authorization':'Bearer unit-test'})
    key = uuid.uuid4()
    assert await runtime.bind_organization(owner, request, scope, key) == (scope, org)
    fresh.assert_awaited_once_with('Bearer unit-test', uuid.UUID(scope.tenant_id), scope.subject_id)
    read.side_effect = None
    read.return_value = {'mode':'internal'}
    assert await runtime.bind_organization(owner, request, scope, key) is owner
    read.return_value = {'mode':'org:internal', 'organization_id':str(uuid.uuid4())}
    with pytest.raises(AccountingError, match='forbidden'):
        await runtime.bind_organization(owner, request, scope, key)
    monkeypatch.delenv('USER_SCOPED_AUTHORITY_REQUIRED')
    read.return_value = {'mode':'org:internal', 'organization_id':str(org)}
    assert await runtime.bind_organization(owner, request, scope, key) == (scope, org)
    fresh.side_effect = HTTPException(403, 'Membership revoked')
    with pytest.raises(HTTPException) as error:
        await runtime.bind_organization(owner, request, scope, key)
    assert error.value.status_code == 403
