# Durable trigger acceptance

The trigger subsystem reuses immutable workflow versions, the compiler policy and PostgreSQL run admission. Managed trigger configuration selects the version and origin. Web hooks authenticate tenant and trigger identity via a raw-body HMAC. Manual triggers use the existing human identity and idempotency header. Schedules use the UTC occurrence as their event identity.

Each accepted event uses the organization lock shared with workflow mutations and the row lock on its trigger. Admission checks trigger state, current execution authority and rate/concurrency limits. The run, initial dispatch intent, audit and receipt commit with the schedule cursor update when applicable. Database uniqueness protects the receipt identity. Redis carries eventual node deliveries after the transaction commits.

The scheduler uses PostgreSQL time and non-blocking locks to select due triggers across tenants. Multiple scheduler replicas can safely poll the same organizations. IANA wall-clock conversion makes DST ambiguity explicit. Missed and overlapping slots follow the configured bounded policy. Operational procedures are in the [trigger runbook](../operations/triggers.md).
