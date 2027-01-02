# Plane-backed listing service

[Startup consumers](https://github.com/hyperme-sh/docs/blob/main/architecture/startup-consumers.md) ·
[Roadmap](https://github.com/hyperme-sh/docs/blob/main/planning/roadmap.md) ·
[Plane contract](https://github.com/hyperme-sh/plane/pull/85)

For the TEST listing deployment set MARKETPLACE_LISTINGS_ONLY=1 on the existing
container. Bind AUTH_SERVICE_URL, ACL_SERVICE_URL and HYPERMESH_PLANE_URL to
the respective service origins. Use the [Marketplace service grant](plane.marketplace.listings.md) for Plane. The listing process needs no database configuration or migrations.

The seller sends a bearer and X-Tenant-ID to POST /api/v1/marketplace/listings.
Auth /auth/me must confirm the same tenant and ACL must allow creation for
the authenticated person. Supply a stable UUID Idempotency-Key and the same
listing fields on every deployment. The response is HTTP 201 with the original
id, seller_id and tenant_id. A changed payload conflicts. GET on the collection
and GET by id require the same tenant binding. A foreign tenant header returns 403.

This limited surface exposes no updates, purchases, usage or entitlement routes.
The existing full application and its SQL dependencies remain pending migration
under #12. Do not switch an existing full deployment to the listing-only surface.
