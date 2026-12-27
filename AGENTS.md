# Contributor guidance

Standing operating rules live in [FyberLabs/infra `AGENTS.md`](https://github.com/FyberLabs/infra/blob/main/AGENTS.md). Design, architecture, and the public roadmap live in [hyperme-sh/docs](https://github.com/hyperme-sh/docs).

The application lives in `src/marketplace_service`. Preserve tenant and subject scope, entitlement checks, idempotent purchases, and transactional event writes.

See [README.md](README.md) for development instructions. Run unit and contract checks in CI.
