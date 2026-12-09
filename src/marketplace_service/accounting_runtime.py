"""Trusted server selection; no request selects an accounting fallback."""
import os
import uuid
from controlplane_accounting import AccountingError
from controlplane_api.config import settings
from controlplane_accounting.config import configured_backend
from marketplace_service.accounting import PurchaseAccounting
from marketplace_service.infrastructure.persistence.accounting_journal import PostgresJournal


def configured():
    mode = os.environ.get('ACCOUNTING_BACKEND')
    config=dict(os.environ)
    dsn=(config.get('ACCOUNTING_DATABASE_URL') or settings.database_url).replace('postgresql+asyncpg://','postgresql://').replace('postgresql+psycopg://','postgresql://')
    config['ACCOUNTING_DATABASE_URL']=dsn
    units=tuple(config.get('MARKETPLACE_ACCOUNTING_UNITS','access,tokens,milliseconds').split(','))
    backend=configured_backend(config,authorize=lambda scope,op:op!='grant',units=units)
    return PurchaseAccounting(backend,PostgresJournal(dsn),mode=mode or 'internal')


async def bind_organization(owner, request, scope, request_id):
    """Keep original actor intents; bind new org intents before quota mutations."""
    try:
        saved = await owner.journal.read(scope, request_id)
    except AccountingError as exc:
        if exc.code != 'not_found':
            raise
        saved = None
    required = os.environ.get('USER_SCOPED_AUTHORITY_REQUIRED') == '1'
    org_intent = saved is not None and saved['mode'].startswith('org:')
    if not required and not org_intent:
        return owner
    from marketplace_service.organization_authority import billing_context
    fact = await billing_context(request.headers.get('authorization', ''),
        uuid.UUID(scope.tenant_id), scope.subject_id)
    if saved is not None and not org_intent:
        # Historical references retain their original actor principal.
        return owner
    if org_intent and saved.get('organization_id') != str(fact.organization_id):
        raise AccountingError('forbidden')
    return owner.for_organization(scope, fact.organization_id, request_id)
