"""Buyer/listing scoped purchasing; pricing and payment rails belong to backends."""
from dataclasses import asdict
import secrets
import time
import uuid
from controlplane_accounting import AccountingError, Mutation, Quantity


class PurchaseAccounting:
    def __init__(self, backend, journal, *, mode, organization_id=None):
        self.backend, self.journal, self.mode = backend, journal, mode
        self.organization_id = organization_id

    def for_organization(self, actor, organization_id, listing):
        from controlplane_accounting.organization import OrganizationBackend
        async def entitlement_reference(scope, resource):
            row = await self.journal.read(scope, listing)
            if (row.get('organization_id') != str(organization_id)
                    or row['mode'] != 'org:' + self.mode or resource != self.resource(listing)):
                raise AccountingError('forbidden')
            return row.get('accounting_ref')
        return PurchaseAccounting(OrganizationBackend(self.backend, actor=actor,
            organization_id=str(organization_id), entitlement_reference=entitlement_reference),
            self.journal, mode='org:' + self.mode, organization_id=str(organization_id))

    def check_binding(self, row):
        if row['mode'] != self.mode or row.get('organization_id') != self.organization_id:
            raise AccountingError('conflict')

    @staticmethod
    def resource(listing): return 'listing:'+str(listing)

    @staticmethod
    def purchase_id(scope, listing):
        return uuid.uuid5(uuid.NAMESPACE_URL, f'marketplace:{scope.tenant_id}:{scope.subject_id}:{listing}')

    def mutation(self, scope, listing, operation):
        return Mutation(scope, f'purchase.{self.purchase_id(scope, listing)}.{operation}')

    async def buy(self, scope, listing, quantity, price_type):
        if quantity.amount <= 0: raise AccountingError('invalid_request')
        initial = dict(stage='pending', attempt=0, mode=self.mode, organization_id=self.organization_id, listing_id=str(listing), quantity=asdict(quantity),
            price_type=price_type, purchase_id=str(self.purchase_id(scope,listing)),license_key=secrets.token_urlsafe(32))
        row = await self.journal.create(scope,listing,initial)
        self.check_binding(row)
        if any(row[k] != initial[k] for k in ('mode','listing_id','quantity','price_type')):
            raise AccountingError('conflict')
        caps = await self.backend.capabilities(scope)
        if self.organization_id is not None and not caps.reference_entitlements:
            raise AccountingError('unsupported')
        if not {'quote','reserve','commit','entitlement','record_usage'} <= set(caps.operations) or quantity.unit not in caps.units:
            raise AccountingError('unsupported')
        for _ in range(2):
            if row['stage'] != 'pending': break
            attempt = row.get('attempt', 0)
            suffix = '' if attempt == 0 else '.'+str(attempt)
            quote = await self.backend.quote(self.mutation(scope,listing,'quote'+suffix),self.resource(listing),quantity)
            try:
                reservation = await self.backend.reserve(self.mutation(scope,listing,'reserve'+suffix),quote.quote_id,quantity)
            except AccountingError as exc:
                if exc.code != 'expired': raise
                # Reserve replays an existing allocation before checking quote
                # expiry. An expired result proves this attempt allocated none.
                row = await self.journal.transition(scope,listing,'pending',
                    {'attempt':attempt+1}, expected_attempt=attempt)
                continue
            row = await self.journal.transition(scope,listing,'pending',dict(stage='reserved',
                accounting_ref=reservation.reservation_id,expires_at=reservation.expires_at), expected_attempt=attempt)
        if row['stage'] == 'pending': raise AccountingError('unavailable')
        await self.authorize(scope, listing, row=row, allow_reserved=True)
        if row['stage']=='reserved':
            await self.backend.commit(self.mutation(scope,listing,'commit'),row['accounting_ref'],quantity)
            row = await self.journal.transition(scope,listing,'reserved',{'stage':'complete'})
        await self.authorize(scope,listing,row=row)
        return row

    async def authorize(self, scope, listing, *, row=None, allow_reserved=False):
        row = row or await self.journal.read(scope,listing)
        self.check_binding(row)
        if row['mode'] != self.mode or row['listing_id'] != str(listing): raise AccountingError('conflict')
        allowed_stages = ('reserved','complete') if allow_reserved else ('complete',)
        if row['stage'] not in allowed_stages: raise AccountingError('conflict')
        entitlement = await self.backend.entitlement(scope,self.resource(listing))
        if (not entitlement.allowed or entitlement.resource!=self.resource(listing)
                or entitlement.expires_at<=int(time.time()) or row['expires_at']<=int(time.time())):
            raise AccountingError('forbidden')
        return row

    async def usage(self, scope, listing, quantity, identifier):
        row = await self.authorize(scope,listing)
        if quantity.unit != row['quantity']['unit']: raise AccountingError('invalid_request')
        return await self.backend.record_usage(Mutation(scope,'listing-usage.'+str(identifier)),
            'listing.usage',self.resource(listing),quantity)
