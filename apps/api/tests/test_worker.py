def test_worker_has_json_only_bounded_configuration(monkeypatch):
    monkeypatch.setenv("AGENTFORGE_DATABASE_URL", "postgresql+psycopg://localhost/db")
    monkeypatch.setenv("AGENTFORGE_REDIS_URL", "redis://localhost/0")
    from app.core.config import get_settings

    get_settings.cache_clear()
    from app.workers.celery_app import celery_app, health_payload

    # Resolve the real broker transport without connecting to an external provider.
    with celery_app.connection_for_read() as connection:
        assert connection.transport.driver_type == "redis"
    assert celery_app.conf.accept_content == ["json"]
    assert celery_app.conf.task_time_limit == 15
    assert celery_app.conf.broker_connection_max_retries == 5
    assert health_payload() == {"status": "ok", "service": "worker", "contract_version": 1}
    get_settings.cache_clear()
