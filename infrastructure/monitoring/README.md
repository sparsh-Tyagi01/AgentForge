# AgentForge operator telemetry

Start the private local stack with a unique Grafana password and the Compose overlay.

```sh
export AGENTFORGE_GRAFANA_ADMIN_PASSWORD="$(openssl rand -base64 32)"
docker compose -f docker-compose.yml -f docker-compose.observability.yml up -d --build --wait
```

Grafana is on http://127.0.0.1:3001. Sign in as `admin` and open **AgentForge → AgentForge operations**. Tempo is available as a Grafana data source. A server-issued `X-Request-ID` or workflow correlation UUID becomes the trace ID when its hyphens are removed. Search by that ID in Explore. Prometheus, collector, Tempo and Alertmanager have no host port. The local Alertmanager receiver keeps alerts on the operator plane. Configure a private notification receiver under deployment management to page on-call staff.

The overlay uses the pinned standalone Prometheus, Grafana, Alertmanager, Tempo and OpenTelemetry Collector releases. Their telemetry interfaces are separate from the customer API. The development overlay uses loopback access and private Docker networks. Use authenticated access, infrastructure IAM, encryption at rest, and TLS between workloads and the telemetry plane in production.

Validate rules and alert behavior with the shipped Prometheus version.

```sh
docker compose -f docker-compose.yml -f docker-compose.observability.yml --env-file .env.example run --rm --no-deps --entrypoint /bin/promtool prometheus check config /etc/prometheus/prometheus.yml
docker compose -f docker-compose.yml -f docker-compose.observability.yml --env-file .env.example run --rm --no-deps -v "$PWD/infrastructure/monitoring:/rules:ro" -w /rules --entrypoint /bin/promtool prometheus test rules alert-tests.yaml
```

See the [incident runbook](../../docs/operations/observability.md). [OpenTelemetry export documentation](https://opentelemetry.io/docs/languages/python/exporters/) · [Prometheus rule tests](https://prometheus.io/docs/prometheus/latest/configuration/unit_testing_rules/) · [Grafana Prometheus data source](https://grafana.com/docs/grafana/latest/datasources/prometheus/)
