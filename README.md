# Marketplace service

Tenant-authorized listings, scoped purchases, usage and transactional events. Runtime is src/marketplace_service; factory is
marketplace_service.app.create_app. The embedded version remains 0.1.0.

## Development

Python 3.13 and uv 0.11.26 are required. Run
`bash scripts/check-package.sh --fixtures` for source, installed-wheel and
rebuilt-source unit/contracts. Verified dependency fixtures are temporary build
inputs, not service release distributions. Integration and e2e run only in the
central scheduled marketplace-service-installed lane.

## Purchase and usage accounting

The service uses controlplane-accounting for tenant-scoped purchases and usage. Apply the packaged accounting and outbox migrations before starting the service. Each listing specifies an integer quantity and unit. A purchase reserves and commits that quantity and returns its accounting reference. Access checks the buyer, tenant, required attribute and current entitlement.

`ACCOUNTING_BACKEND` defaults to `internal`. Configure `ACCOUNTING_DATABASE_URL` for the journal or use the service database. The HTTP backend uses `ACCOUNTING_URL` and `ACCOUNTING_TOKEN`. Usage requests include a UUID identifier, a positive integer quantity and a unit. Retrying the same operation preserves the original purchase or usage record.

Purchases created before accounting references were available retain their original owner. Import their entitlements into the configured accounting backend before serving those purchases from this deployment.

## Transactional events

Each business write and its event use the same request database transaction.
The service calls its explicit outbox function, never the shared publisher or
Service Bus for outgoing publication. Incoming events use PostgreSQL delivery.
Event IDs derive from service, tenant, business ID and event type;
replay preserves the original envelope and rejects changed facts. Error responses
roll back request writes. Saved neutral operations can retry their projection without repeating provider work.

Apply the packaged `migrations/0002_outbox.sql` in the owner schema
before adopting this writer. Run the Events HTTP relay (Events #43 or newer, in its own environment)
worker against that same owner database with its trusted tenant inventory and
receiver credential. The web process never delivers or acknowledges events.
Previous replicas remain schema-compatible; drain old writers during rollout to
obtain atomic publication everywhere. The obsolete monorepo runtime duplicate
is removed; historical tests remain, and the root `src` tree is authoritative.

Rollback/commit, outbox insert failure and retry contracts run in PR CI. Real
PostgreSQL transaction checks are registered in the central scheduled batch only.

### Organization quotas

`USER_SCOPED_AUTHORITY_REQUIRED=1` obtains fresh selected-organization billing
authority from the HTTPS `USER_AUTHORITY_URL` before neutral purchase, access or
usage. An optional `USER_AUTHORITY_CA_FILE` supplies the owner CA. New purchases
persist their organization and a distinct `org:<backend>` mode before allocation.
Buyer-private journals, licenses and references stay private; quota and usage are
organization-owned. Exact journal references select entitlement, so another
member's purchase never substitutes authorization. Older HTTP peers without the
optional reference capability refuse organization work.

Historical actor purchases retain their original scope. Switching organizations
cannot retarget an existing purchase; organization-bound purchases always require
fresh authority, including after the configuration flag is removed. Earlier
workers refuse the new mode.

The owner wheel is an internal container build input, not a standalone published
package. Installed-wheel checks run outside the checkout with `--no-config` and
explicit overrides from the frozen application lock (verified local dependency
wheels in fixture mode). Upstream Git requirements are not mutually consistent
without that lock; reconciling their standalone package metadata is an unresolved
prerequisite before any independently installable wheel distribution.

Main qualifies and publishes the neutral runtime to `runtime:latest`,
`core:latest`, and immutable `sha-<revision>` GHCR tags.

Container source archives, build records and recipient replacement instructions
are described in [licenses/SOURCES.md](licenses/SOURCES.md). CI verifies exact
installed source pairing and loads compatible modified libraries without starting
a service.

## Runtime distribution

Runtime builds do not download or bundle third-party source archives. Owner
LICENSE/NOTICE and dependency legal texts remain in the image. Source-bundle
records describe earlier builds only; no separate source container is introduced.

## Verify an Azure runtime release

The main-only **Publish the qualified runtime version to Azure** workflow
publishes the qualified image under the authorized `vX.Y.Z` in the release
registry. Supply the successful main `package.yml` run that qualified the version.
The publisher records the signed manifest and portable Sigstore bundle in its
successful run summary.

Decode the value labeled `ACR manifest base64` with the command below. Save the
**Verified Sigstore bundle** JSON block from the same run as
`runtime-release-bundle.json`. Set `WORKFLOW_SHA` to the full commit SHA of that
publishing workflow run. The manifest's `source_sha` identifies the image source.

```sh
printf '%s' "$MANIFEST_BASE64" | base64 -d > runtime-release-manifest.json
gh attestation trusted-root --hostname github.com > trusted-root.jsonl
repository_id=$(gh api repos/hyperme-sh/marketplace-service --jq '.id | tostring')
gh attestation verify runtime-release-manifest.json --repo hyperme-sh/marketplace-service \
  --bundle runtime-release-bundle.json --custom-trusted-root trusted-root.jsonl \
  --signer-workflow hyperme-sh/marketplace-service/.github/workflows/publish-azure-runtime.yml \
  --source-ref refs/heads/main --source-digest "$WORKFLOW_SHA" \
  --signer-digest "$WORKFLOW_SHA" --format json |
  jq -e --arg id "$repository_id" \
    '[.[].verificationResult.signature.certificate.sourceRepositoryIdentifier] == [$id]'
```

Confirm that the manifest's `test_run_id` names a successful `package.yml`
run for `source_sha`. For an authorized promotion, use
`docker buildx imagetools inspect IMAGE:vX.Y.Z --format '{{printf "%s" .Manifest.Digest}}'`
and repeat for `latest` in both registries. Each result must equal the signed
manifest's `digest` for the promoted version. Deploy and pull using the
authorized version tag.

## Container image selection

Container builds and CI select images by explicit version tags (including
`latest` on main). CI checks
Dockerfiles, Compose files, and workflow image declarations for digest selectors.
A resolved digest may be recorded as provenance.

See [Plane-backed listing deployment](docs/features/plane-listings.md) for the scoped TEST runtime.
