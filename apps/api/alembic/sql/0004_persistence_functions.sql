-- Frozen with revision 0004. Functions run as the caller, never SECURITY DEFINER.
CREATE FUNCTION agentforge_json_has_credentials(value jsonb, depth integer DEFAULT 0)
RETURNS boolean LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE k text; child jsonb; normalized text;
BEGIN
    IF depth > 64 THEN RETURN true; END IF;
    IF jsonb_typeof(value) = 'object' THEN
        FOR k, child IN SELECT * FROM jsonb_each(value) LOOP
            normalized := lower(replace(regexp_replace(k, '([a-z0-9])([A-Z])', '\1_\2', 'g'), '-', '_'));
            IF normalized IN ('access_token','refresh_token','id_token','client_secret','api_key',
                              'password','private_key','authorization','secret_access_key')
               OR agentforge_json_has_credentials(child, depth+1) THEN RETURN true; END IF;
        END LOOP;
    ELSIF jsonb_typeof(value) = 'array' THEN
        FOR child IN SELECT * FROM jsonb_array_elements(value) LOOP
            IF agentforge_json_has_credentials(child, depth+1) THEN RETURN true; END IF;
        END LOOP;
    ELSIF jsonb_typeof(value) = 'string' THEN
        RETURN (value #>> '{}') ~* '(Bearer\s+[A-Za-z0-9_./+=:-]{8,}|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,}|xox[bpars]-[A-Za-z0-9-]{16,}|sk-(proj-)?[A-Za-z0-9_-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)';
    END IF;
    RETURN false;
END $$;

CREATE FUNCTION agentforge_immutable_definition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'published definitions are immutable' USING ERRCODE='23514'; END $$;

CREATE FUNCTION agentforge_published_hash() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.graph_hash := encode(sha256(convert_to(NEW.graph_jsonb::text,'UTF8')),'hex');
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_immutable_bindings() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE field text;
BEGIN
    FOREACH field IN ARRAY string_to_array('id,organization_id,created_at,' || TG_ARGV[0], ',') LOOP
        IF field <> '' AND to_jsonb(NEW)->field IS DISTINCT FROM to_jsonb(OLD)->field THEN
            RAISE EXCEPTION 'resource ownership or binding is immutable' USING ERRCODE='23514';
        END IF;
    END LOOP;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_status_transition() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM OLD.status
       AND NOT COALESCE((TG_ARGV[0]::jsonb -> OLD.status) ? NEW.status, false) THEN
        RAISE EXCEPTION 'invalid persisted state transition' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_workflow_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.draft_revision < OLD.draft_revision OR NEW.draft_revision > OLD.draft_revision+1
       OR ((NEW.draft_jsonb IS DISTINCT FROM OLD.draft_jsonb OR NEW.name IS DISTINCT FROM OLD.name)
           AND NEW.draft_revision <> OLD.draft_revision+1) THEN
        RAISE EXCEPTION 'draft changes require the next revision' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_trigger_configuration() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.type = 'cron' AND NEW.cron_expression IS NULL)
       OR (NEW.time_zone IS NOT NULL AND NOT EXISTS(SELECT 1 FROM pg_timezone_names WHERE name=NEW.time_zone)) THEN
        RAISE EXCEPTION 'invalid persisted schedule configuration' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_output_reference() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='node_runs' THEN
        PERFORM 1 FROM workflow_runs WHERE organization_id=NEW.organization_id AND id=NEW.run_id FOR KEY SHARE;
    END IF;
    IF NEW.output_ref IS NOT NULL AND NEW.output_ref !~
       ('^artifact://' || NEW.organization_id::text || '/[0-9a-f-]{36}$') THEN
        RAISE EXCEPTION 'output references must be tenant-bound opaque artifact references' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_attempt_sequence() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE last_number integer; last_fence bigint;
BEGIN
    PERFORM 1 FROM node_runs WHERE organization_id=NEW.organization_id
        AND run_id=NEW.run_id AND id=NEW.node_run_id FOR UPDATE;
    SELECT COALESCE(max(attempt_no),0), COALESCE(max(fencing_token),0) INTO last_number,last_fence
        FROM node_attempts WHERE organization_id=NEW.organization_id AND node_run_id=NEW.node_run_id;
    IF NEW.attempt_no <> last_number+1 OR NEW.fencing_token <= last_fence
       OR NEW.lease_expires_at <= NEW.created_at THEN
        RAISE EXCEPTION 'attempt number and fence must advance with a valid lease' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_approval_binding() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE expected text;
BEGIN
    expected := encode(sha256(convert_to(jsonb_build_object(
        'organization_id', NEW.organization_id,'run_id',NEW.run_id,'node_run_id',NEW.node_run_id,
        'connection_id',NEW.connection_id,'policy_version_id',NEW.policy_version_id,
        'tool',NEW.tool,'target',NEW.target_jsonb,'arguments',NEW.arguments_jsonb)::text,'UTF8')),'hex');
    IF TG_OP='INSERT' THEN NEW.action_hash := expected;
    ELSIF expected <> OLD.action_hash OR NEW.action_hash <> OLD.action_hash
          OR NEW.expires_at IS DISTINCT FROM OLD.expires_at THEN
        RAISE EXCEPTION 'approval action binding is immutable' USING ERRCODE='23514';
    END IF;
    IF NEW.status IN ('APPROVED','CONSUMED') THEN
        IF NEW.expires_at <= clock_timestamp() OR NOT EXISTS(
            SELECT 1 FROM memberships m JOIN users u ON u.id=m.user_id
            WHERE m.organization_id=NEW.organization_id AND m.user_id=NEW.approver_id
              AND m.role IN ('owner','admin','approver') AND u.active) THEN
            RAISE EXCEPTION 'approval is expired or approver is ineligible' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_freeze_evaluation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1 FROM evaluation_suites WHERE organization_id=NEW.organization_id AND id=NEW.suite_id FOR UPDATE;
    UPDATE evaluation_suites SET frozen_at=clock_timestamp()
        WHERE organization_id=NEW.organization_id AND id=NEW.suite_id AND frozen_at IS NULL;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_evaluation_definition() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE tenant uuid; suite uuid; frozen timestamptz;
BEGIN
    IF TG_TABLE_NAME='evaluation_suites' THEN
        IF OLD.frozen_at IS NOT NULL THEN
            RAISE EXCEPTION 'evaluation dataset is frozen' USING ERRCODE='23514';
        END IF;
    ELSE
        IF TG_OP='DELETE' THEN tenant:=OLD.organization_id; suite:=OLD.suite_id;
        ELSE tenant:=NEW.organization_id; suite:=NEW.suite_id; END IF;
        SELECT frozen_at INTO frozen FROM evaluation_suites
            WHERE organization_id=tenant AND id=suite FOR UPDATE;
        IF frozen IS NOT NULL THEN
            RAISE EXCEPTION 'evaluation cases are frozen' USING ERRCODE='23514';
        END IF;
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_usage_ledger() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP='INSERT' THEN
        IF num_nonnulls(NEW.run_id, NEW.evaluation_run_id) <> 1
           OR NEW.currency !~ '^[A-Z]{3}$' THEN
            RAISE EXCEPTION 'usage requires one tenant-scoped source and currency' USING ERRCODE='23514';
        END IF;
        NEW.source_run_id := NEW.run_id;
        NEW.source_evaluation_run_id := NEW.evaluation_run_id;
    ELSE
        IF (to_jsonb(NEW)-'run_id'-'evaluation_run_id') IS DISTINCT FROM
           (to_jsonb(OLD)-'run_id'-'evaluation_run_id')
           OR (NEW.run_id IS NOT NULL AND NEW.run_id IS DISTINCT FROM OLD.run_id)
           OR (NEW.evaluation_run_id IS NOT NULL AND NEW.evaluation_run_id IS DISTINCT FROM OLD.evaluation_run_id) THEN
            RAISE EXCEPTION 'usage ledger values are immutable' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_outbox_binding() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.event_key<>OLD.event_key OR NEW.event_type<>OLD.event_type
       OR NEW.schema_version<>OLD.schema_version OR NEW.payload IS DISTINCT FROM OLD.payload
       OR NEW.attempts<OLD.attempts
       OR (OLD.published_at IS NOT NULL AND NEW.published_at IS DISTINCT FROM OLD.published_at)
       OR (NEW.run_id IS DISTINCT FROM OLD.run_id AND (NEW.run_id IS NOT NULL OR OLD.published_at IS NULL))
       OR (NEW.workflow_id IS DISTINCT FROM OLD.workflow_id AND (NEW.workflow_id IS NOT NULL OR OLD.published_at IS NULL))
       OR (NEW.evaluation_run_id IS DISTINCT FROM OLD.evaluation_run_id AND (NEW.evaluation_run_id IS NOT NULL OR OLD.published_at IS NULL)) THEN
        RAISE EXCEPTION 'outbox intent is immutable' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_database_audit_actor() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.actor_kind = 'database' AND NEW.database_actor <> current_user THEN
        RAISE EXCEPTION 'database audit actor must match the authenticated database role' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;

CREATE FUNCTION agentforge_current_attempt_progress() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE old_fence bigint; new_fence bigint;
BEGIN
    IF NEW.current_attempt_id IS DISTINCT FROM OLD.current_attempt_id THEN
        IF NEW.current_attempt_id IS NULL THEN
            RAISE EXCEPTION 'current attempt cannot be cleared' USING ERRCODE='23514';
        END IF;
        SELECT fencing_token INTO new_fence FROM node_attempts WHERE organization_id=NEW.organization_id
            AND run_id=NEW.run_id AND node_run_id=NEW.id AND id=NEW.current_attempt_id;
        SELECT fencing_token INTO old_fence FROM node_attempts WHERE organization_id=OLD.organization_id
            AND node_run_id=OLD.id AND id=OLD.current_attempt_id;
        IF new_fence IS NULL OR new_fence <= COALESCE(old_fence,0) THEN
            RAISE EXCEPTION 'current attempt must advance its fence' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$;

-- Freeze lookups to the migration's actual schema, including isolated integration schemas.
DO $$ DECLARE routine regprocedure; BEGIN
    FOR routine IN SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname=current_schema() AND p.proname LIKE 'agentforge_%' LOOP
        EXECUTE format('ALTER FUNCTION %s SET search_path = %I, pg_catalog',routine,current_schema());
    END LOOP;
END $$;
