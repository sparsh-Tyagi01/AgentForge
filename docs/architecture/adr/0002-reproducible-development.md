# ADR 0002: Locked installs, local services and migrations

Status: Accepted, Stage 01.

Pin direct Python and JavaScript dependencies exactly and commit `uv.lock` and `package-lock.json`. CI and Docker use frozen installs; updates must regenerate locks and execute checks. Node 24 and Python 3.12 are supported runtime lines; `.nvmrc` pins the Node patch. Python containers pin 3.12.12 while host checks may run another 3.12 patch. npm install scripts are disabled for repository dependency installs.

Compose pins version tags for PostgreSQL with pgvector, Redis, Python, Node and uv. These tags can be republished: this is reproducible at the version/lock level, not a byte-identical supply-chain guarantee. Production promotion must record reviewed image digests and scan images. GitHub Actions use major release tags; digest/SHA pinning and automated update policy remain explicit hardening work before production release.

Alembic revision `0001_baseline` creates no application objects. Alembic itself owns `alembic_version`. A one-shot migrator runs before API and worker. Future migrations must be transactional where PostgreSQL allows it and include upgrade, downgrade, compatibility and data-loss notes. Do not enable pgvector or create domain tables before their owning stage.

Local Compose database credentials are disposable development credentials, not a production role design. Redis never becomes authoritative for execution state. PostgreSQL recovery and transactional outbox will be implemented with the runtime stage.
