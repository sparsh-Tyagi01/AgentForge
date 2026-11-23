# ADR 0002: Locked installs, local services and migrations

Status: Accepted, Stage 01.

Pin direct Python and JavaScript dependencies exactly and commit `uv.lock` and `package-lock.json`. CI and Docker use frozen installs; updates must regenerate locks and execute checks. Node 24 and Python 3.12 are supported runtime lines; `.nvmrc` pins the Node patch. Python containers pin 3.12.12 while host checks may run another 3.12 patch. npm install scripts are disabled for repository dependency installs.

Compose and Dockerfiles pin version tags plus registry digests for PostgreSQL with pgvector, Redis, Python, Node and uv. Dependency locks pin downloaded package hashes. Production promotion must additionally scan the resulting application images; builds are not claimed to be byte-identical across platforms. GitHub Actions are pinned to resolved release commit SHAs. Dependency and action updates must be reviewed with lock regeneration and the full CI gate.

Alembic revision `0001_baseline` creates no application objects. Alembic itself owns `alembic_version`. A one-shot migrator runs before API and worker. Future migrations must be transactional where PostgreSQL allows it and include upgrade, downgrade, compatibility and data-loss notes. Do not enable pgvector or create domain tables before their owning stage.

Local Compose database credentials are disposable development credentials, not a production role design. Redis never becomes authoritative for execution state. PostgreSQL recovery and transactional outbox will be implemented with the runtime stage.
