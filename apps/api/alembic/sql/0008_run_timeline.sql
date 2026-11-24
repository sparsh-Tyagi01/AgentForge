CREATE FUNCTION agentforge_append_run_event(
    tenant uuid, run uuid, event_kind text, event_status text,
    node uuid, attempt uuid, artifact uuid, safe_error text
) RETURNS void LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
BEGIN
    -- The run lock serializes offsets with the associated execution transition and commit.
    PERFORM 1 FROM workflow_runs
        WHERE organization_id = tenant AND id = run AND plan_jsonb IS NOT NULL
        FOR NO KEY UPDATE;
    IF NOT FOUND THEN RETURN; END IF;
    INSERT INTO run_timeline_events (
        organization_id, run_id, sequence, created_at, kind, status,
        node_run_id, attempt_id, artifact_id, error_code
    )
    SELECT tenant, run, COALESCE(max(sequence), 0) + 1, clock_timestamp(), event_kind,
           event_status, node, attempt, artifact, safe_error
    FROM run_timeline_events WHERE organization_id = tenant AND run_id = run;
END $$;

CREATE FUNCTION agentforge_debug_artifact(
    tenant uuid, run uuid, node uuid, attempt uuid, artifact_kind text, document jsonb
) RETURNS uuid LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE artifact uuid;
DECLARE size_bytes integer;
BEGIN
    IF jsonb_typeof(document) IS DISTINCT FROM 'object' THEN RETURN NULL; END IF;
    size_bytes := octet_length(document::text);
    INSERT INTO run_debug_artifacts (
        id, organization_id, run_id, node_run_id, attempt_id, kind, field_count, size_bucket
    )
    SELECT gen_random_uuid(), tenant, run, node, attempt, artifact_kind, count(*),
           CASE WHEN size_bytes <= 1024 THEN 'small'
                WHEN size_bytes <= 16384 THEN 'medium' ELSE 'large' END
    FROM jsonb_object_keys(document)
    ON CONFLICT (organization_id, attempt_id, kind) DO NOTHING
    RETURNING id INTO artifact;
    RETURN artifact;
END $$;

CREATE FUNCTION agentforge_capture_run_event() RETURNS trigger
LANGUAGE plpgsql SET search_path FROM CURRENT AS $$
DECLARE artifact uuid;
DECLARE safe_error text;
DECLARE inputs jsonb;
BEGIN
    IF TG_TABLE_NAME = 'workflow_runs' THEN
        IF TG_OP = 'INSERT' OR NEW.status IS DISTINCT FROM OLD.status THEN
            PERFORM agentforge_append_run_event(
                NEW.organization_id, NEW.id, 'run.status', NEW.status, NULL, NULL, NULL, NULL
            );
        END IF;
        IF TG_OP = 'UPDATE' AND OLD.cancel_requested_at IS NULL
            AND NEW.cancel_requested_at IS NOT NULL THEN
            PERFORM agentforge_append_run_event(
                NEW.organization_id, NEW.id, 'run.cancel_requested', 'REQUESTED',
                NULL, NULL, NULL, NULL
            );
        END IF;
    ELSIF TG_TABLE_NAME = 'node_runs' THEN
        IF TG_OP = 'INSERT' OR NEW.status IS DISTINCT FROM OLD.status THEN
            PERFORM agentforge_append_run_event(
                NEW.organization_id, NEW.run_id, 'node.status', NEW.status,
                NEW.id, NULL, NULL, NULL
            );
        END IF;
    ELSE
        IF TG_OP = 'UPDATE' AND NEW.status IS NOT DISTINCT FROM OLD.status THEN RETURN NEW; END IF;
        IF NOT EXISTS (
            SELECT 1 FROM workflow_runs WHERE organization_id = NEW.organization_id
                AND id = NEW.run_id AND plan_jsonb IS NOT NULL
        ) THEN RETURN NEW; END IF;
        IF TG_OP = 'INSERT' AND NEW.status = 'RUNNING' THEN
            SELECT resolved_inputs INTO inputs FROM node_runs WHERE organization_id = NEW.organization_id
                AND run_id = NEW.run_id AND id = NEW.node_run_id;
            artifact := agentforge_debug_artifact(
                NEW.organization_id, NEW.run_id, NEW.node_run_id, NEW.id, 'input', inputs
            );
        ELSIF NEW.status = 'COMPLETED' AND NEW.result_jsonb->>'status' = 'completed' THEN
            artifact := agentforge_debug_artifact(
                NEW.organization_id, NEW.run_id, NEW.node_run_id, NEW.id, 'output',
                NEW.result_jsonb->'outputs'
            );
        END IF;
        IF NEW.error_code IN (
            'UNKNOWN_NODE','INVALID_CONFIG','INVALID_INPUT','INVALID_OUTPUT','UNAUTHORIZED',
            'DEADLINE_EXCEEDED','TIMEOUT','ATTEMPT_LIMIT','NODE_FAILED','INVALID_VALUE',
            'EGRESS_DENIED','HTTP_UNAVAILABLE','HTTP_REJECTED','HTTP_INVALID_RESPONSE','INTERNAL_ERROR'
        ) THEN
            safe_error := NEW.error_code;
        ELSIF NEW.status = 'FAILED' THEN
            safe_error := 'INTERNAL_ERROR';
        ELSIF NEW.status = 'TIMED_OUT' THEN
            safe_error := 'TIMEOUT';
        END IF;
        PERFORM agentforge_append_run_event(
            NEW.organization_id, NEW.run_id, 'attempt.status', NEW.status,
            NEW.node_run_id, NEW.id, artifact, safe_error
        );
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER run_correlation_immutable BEFORE UPDATE ON workflow_runs FOR EACH ROW
EXECUTE FUNCTION agentforge_immutable_bindings('correlation_id');
CREATE TRIGGER run_debugger_event AFTER INSERT OR UPDATE OF status, cancel_requested_at ON workflow_runs
FOR EACH ROW EXECUTE FUNCTION agentforge_capture_run_event();
CREATE TRIGGER run_debugger_event AFTER INSERT OR UPDATE OF status ON node_runs
FOR EACH ROW EXECUTE FUNCTION agentforge_capture_run_event();
CREATE TRIGGER run_debugger_event AFTER INSERT OR UPDATE OF status ON node_attempts
FOR EACH ROW EXECUTE FUNCTION agentforge_capture_run_event();
CREATE TRIGGER timeline_immutable BEFORE UPDATE ON run_timeline_events FOR EACH ROW
EXECUTE FUNCTION agentforge_immutable_bindings(
    'run_id,sequence,node_run_id,attempt_id,artifact_id,kind,status,error_code'
);
CREATE TRIGGER artifact_summary_immutable BEFORE UPDATE ON run_debug_artifacts FOR EACH ROW
EXECUTE FUNCTION agentforge_immutable_bindings(
    'run_id,node_run_id,attempt_id,kind,field_count,size_bucket'
);
