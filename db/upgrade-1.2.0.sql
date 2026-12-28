-- Oxy 1.2.0, for a database that already ran db/schema.sql (a fresh stack gets this from schema.sql).
-- A database older than 1.1.8 runs the earlier db/upgrade-*.sql first. Run this as the database's owner:
--   docker compose exec -T postgres psql -U postgres -d oxy -v ON_ERROR_STOP=1 < db/upgrade-1.2.0.sql
-- It is one transaction. It adds columns to tool_approvals, three functions, two triggers, and
-- takes the browser roles' write access to the approvals table away. It changes no rows of yours,
-- and running it twice changes nothing more. Each marked block is the one in db/schema.sql
-- (tests/test_tool_approval.py keeps them equal).

BEGIN;

-- >>> tool approvals: columns
-- A request is one exact call: request_canonical is the text that was hashed, is shown to
-- the person and is sent. One approval releases one call: pending, approved, used.
ALTER TABLE tool_approvals ADD COLUMN IF NOT EXISTS request_canonical TEXT;
ALTER TABLE tool_approvals ADD COLUMN IF NOT EXISTS request_hash TEXT;
ALTER TABLE tool_approvals ADD COLUMN IF NOT EXISTS used_at TIMESTAMPTZ;
ALTER TABLE tool_approvals ADD COLUMN IF NOT EXISTS tool_call_log_id UUID REFERENCES tool_call_logs(id) ON DELETE SET NULL;
ALTER TABLE tool_approvals ADD COLUMN IF NOT EXISTS outcome TEXT CHECK (outcome IN ('success', 'failed'));
ALTER TABLE tool_approvals DROP CONSTRAINT IF EXISTS tool_approvals_status_check;
ALTER TABLE tool_approvals ADD CONSTRAINT tool_approvals_status_check
    CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'used'));
CREATE INDEX IF NOT EXISTS idx_tool_approvals_claim ON tool_approvals(agent_session_id, request_hash, status);
-- <<< tool approvals: columns

-- >>> tool approvals: functions
-- The engine asks with the exact call it would send; the answer says whether to send it.
-- One transaction: the session is checked, the approval is spent and the call's audit row is
-- written together, or nothing is. Times are the database's.
CREATE OR REPLACE FUNCTION public.fn_claim_tool_approval(
    p_organization_id UUID,
    p_session_id UUID,
    p_requested_by UUID,
    p_tool_id UUID,
    p_tool_name TEXT,
    p_risk_level TEXT,
    p_request TEXT,
    p_log_parameters JSONB
) RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_hash TEXT := encode(sha256(convert_to(p_request, 'UTF8')), 'hex');
    v_session agent_sessions%ROWTYPE;
    v_row tool_approvals%ROWTYPE;
    v_id UUID;
    v_log UUID;
BEGIN
    IF COALESCE(auth.jwt() ->> 'role', '') <> 'service_role'
       AND NOT (auth.jwt() = '{}'::JSONB AND session_user = 'postgres') THEN
        RAISE EXCEPTION 'permission denied for function fn_claim_tool_approval' USING ERRCODE = '42501';
    END IF;

    -- One claim of a session at a time: identical calls share one request, one approval runs
    -- once and the limit of waiting requests holds under concurrency.
    PERFORM pg_advisory_xact_lock(hashtextextended(p_session_id::TEXT, 0));

    -- FOR SHARE: a kill that arrives now waits for this transaction; an earlier one is seen.
    SELECT * INTO v_session FROM agent_sessions
     WHERE id = p_session_id AND organization_id = p_organization_id FOR SHARE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'session_unknown');
    ELSIF v_session.status = 'killed' OR v_session.kill_requested_at IS NOT NULL THEN
        RETURN jsonb_build_object('outcome', 'session_killed');
    ELSIF v_session.status NOT IN ('pending', 'running') THEN
        RETURN jsonb_build_object('outcome', 'session_ended');
    END IF;

    UPDATE tool_approvals SET status = 'expired', updated_at = now()
     WHERE agent_session_id = p_session_id AND status IN ('pending', 'approved') AND expires_at <= now();

    SELECT * INTO v_row FROM tool_approvals
     WHERE organization_id = p_organization_id AND agent_session_id = p_session_id AND request_hash = v_hash
       AND (status IN ('pending', 'approved') OR (status = 'rejected' AND approved_at > now() - INTERVAL '1 hour'))
     ORDER BY created_at DESC
     LIMIT 1 FOR UPDATE;

    IF FOUND THEN
        IF v_row.status <> 'approved' THEN
            RETURN jsonb_build_object('outcome', v_row.status, 'approval_id', v_row.id);
        END IF;
        INSERT INTO tool_call_logs (organization_id, agent_session_id, tool_id, tool_name, input_parameters,
                                    approval_required, approved_by, approved_at, status)
        VALUES (p_organization_id, p_session_id, p_tool_id, p_tool_name, COALESCE(p_log_parameters, '{}'::JSONB),
                TRUE, v_row.approved_by, v_row.approved_at, 'running')
        RETURNING id INTO v_log;
        UPDATE tool_approvals SET status = 'used', used_at = now(), tool_call_log_id = v_log, updated_at = now()
         WHERE id = v_row.id;
        RETURN jsonb_build_object('outcome', 'release', 'approval_id', v_row.id, 'log_id', v_log,
                                  'request', v_row.request_canonical);
    END IF;

    IF (SELECT count(*) FROM tool_approvals WHERE agent_session_id = p_session_id AND status = 'pending') >= 20 THEN
        RETURN jsonb_build_object('outcome', 'too_many_pending');
    END IF;

    INSERT INTO tool_approvals (organization_id, tool_id, tool_name, agent_session_id, requested_by, risk_level,
                                status, request_canonical, request_hash, expires_at)
    VALUES (p_organization_id, p_tool_id, p_tool_name, p_session_id, p_requested_by, COALESCE(p_risk_level, 'medium'),
            'pending', p_request, v_hash, now() + INTERVAL '1 hour')
    RETURNING id INTO v_id;
    INSERT INTO admin_audit_logs (organization_id, actor_id, actor_type, event_type, metadata)
    VALUES (p_organization_id, p_requested_by, 'user', 'tool_approval_requested',
            jsonb_build_object('approval_id', v_id, 'tool_id', p_tool_id, 'tool_name', p_tool_name,
                               'agent_session_id', p_session_id, 'request_sha256', v_hash));
    RETURN jsonb_build_object('outcome', 'created', 'approval_id', v_id);
END;
$$;

-- One decision per request, by an owner or admin of the request's own organization who did
-- not make the call. The first decision wins. An approval has to be used within 10 minutes.
CREATE OR REPLACE FUNCTION public.fn_decide_tool_approval(
    p_approval_id UUID,
    p_user_id UUID,
    p_approve BOOLEAN,
    p_reason TEXT
) RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_row tool_approvals%ROWTYPE;
    v_role TEXT;
BEGIN
    IF COALESCE(auth.jwt() ->> 'role', '') <> 'service_role'
       AND NOT (auth.jwt() = '{}'::JSONB AND session_user = 'postgres') THEN
        RAISE EXCEPTION 'permission denied for function fn_decide_tool_approval' USING ERRCODE = '42501';
    END IF;
    IF p_approve IS NULL OR p_user_id IS NULL THEN
        RAISE EXCEPTION 'a decision needs a person and an answer';
    END IF;

    SELECT * INTO v_row FROM tool_approvals WHERE id = p_approval_id FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'not_found');
    END IF;
    SELECT role INTO v_role FROM organization_members
     WHERE organization_id = v_row.organization_id AND user_id = p_user_id AND status = 'active';
    IF v_role IS NULL THEN
        -- Not a member: the same answer as for a request that does not exist.
        RETURN jsonb_build_object('outcome', 'not_found');
    ELSIF v_role NOT IN ('owner', 'admin') THEN
        RETURN jsonb_build_object('outcome', 'forbidden');
    ELSIF v_row.requested_by IS NULL OR v_row.requested_by = p_user_id THEN
        RETURN jsonb_build_object('outcome', 'own_request');
    ELSIF v_row.status <> 'pending' THEN
        RETURN jsonb_build_object('outcome', 'closed', 'status', v_row.status);
    ELSIF v_row.expires_at <= now() OR v_row.request_hash IS NULL THEN
        RETURN jsonb_build_object('outcome', 'closed', 'status', 'expired');
    END IF;

    UPDATE tool_approvals
       SET status = CASE WHEN p_approve THEN 'approved' ELSE 'rejected' END,
           approved_by = p_user_id,
           approved_at = now(),
           rejection_reason = CASE WHEN p_approve THEN NULL ELSE p_reason END,
           expires_at = CASE WHEN p_approve THEN now() + INTERVAL '10 minutes' ELSE expires_at END,
           updated_at = now()
     WHERE id = p_approval_id
    RETURNING * INTO v_row;
    INSERT INTO admin_audit_logs (organization_id, actor_id, actor_type, event_type, metadata)
    VALUES (v_row.organization_id, p_user_id, 'user',
            CASE WHEN p_approve THEN 'tool_approval_approved' ELSE 'tool_approval_rejected' END,
            jsonb_build_object('approval_id', v_row.id, 'tool_id', v_row.tool_id, 'tool_name', v_row.tool_name,
                               'agent_session_id', v_row.agent_session_id, 'request_sha256', v_row.request_hash));
    RETURN jsonb_build_object('outcome', 'decided', 'status', v_row.status, 'tool_name', v_row.tool_name,
                              'expires_at', CASE WHEN p_approve THEN v_row.expires_at END);
END;
$$;

-- Every change of an approval requirement is recorded, also one made around the engine.
CREATE OR REPLACE FUNCTION public.fn_record_approval_requirement()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_old JSONB := to_jsonb(OLD);
    v_new JSONB := CASE WHEN TG_OP = 'UPDATE' THEN to_jsonb(NEW) ELSE '{}'::JSONB END;
BEGIN
    -- The platform's tools have no organization; a deleted organization takes its log with it.
    IF OLD.organization_id IS NOT NULL
       AND EXISTS (SELECT 1 FROM organizations WHERE id = OLD.organization_id)
       AND ((TG_OP = 'DELETE' AND (v_old ->> 'requires_approval')::BOOLEAN IS TRUE)
            OR (TG_OP = 'UPDATE' AND (v_old -> 'requires_approval' IS DISTINCT FROM v_new -> 'requires_approval'
                                      OR v_old -> 'mcp_server_id' IS DISTINCT FROM v_new -> 'mcp_server_id'))) THEN
        INSERT INTO admin_audit_logs (organization_id, actor_id, actor_type, event_type, metadata)
        VALUES (OLD.organization_id, auth.uid(), CASE WHEN auth.uid() IS NULL THEN 'system' ELSE 'user' END,
                'approval_requirement_changed',
                jsonb_build_object('table', TG_TABLE_NAME, 'id', OLD.id, 'change', lower(TG_OP),
                                   'before', v_old -> 'requires_approval', 'after', v_new -> 'requires_approval',
                                   'server_before', v_old -> 'mcp_server_id', 'server_after', v_new -> 'mcp_server_id'));
    END IF;
    RETURN NULL;
END;
$$;

REVOKE ALL ON FUNCTION public.fn_claim_tool_approval(UUID, UUID, UUID, UUID, TEXT, TEXT, TEXT, JSONB) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.fn_decide_tool_approval(UUID, UUID, BOOLEAN, TEXT) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.fn_record_approval_requirement() FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.fn_claim_tool_approval(UUID, UUID, UUID, UUID, TEXT, TEXT, TEXT, JSONB) TO service_role;
GRANT EXECUTE ON FUNCTION public.fn_decide_tool_approval(UUID, UUID, BOOLEAN, TEXT) TO service_role;
-- <<< tool approvals: functions

-- >>> tool approvals: triggers
DROP TRIGGER IF EXISTS trg_tools_approval_requirement ON tools;
CREATE TRIGGER trg_tools_approval_requirement
    AFTER UPDATE OR DELETE ON tools FOR EACH ROW EXECUTE FUNCTION fn_record_approval_requirement();
DROP TRIGGER IF EXISTS trg_mcp_servers_approval_requirement ON mcp_servers;
CREATE TRIGGER trg_mcp_servers_approval_requirement
    AFTER UPDATE OR DELETE ON mcp_servers FOR EACH ROW EXECUTE FUNCTION fn_record_approval_requirement();
-- <<< tool approvals: triggers

-- >>> tool approvals: policies
-- The engine alone writes this table. A signed-in member reads their own requests, or all
-- of the organization's as its owner or admin.
DROP POLICY IF EXISTS tool_approvals_update_admin ON tool_approvals;
DROP POLICY IF EXISTS tool_approvals_select_org ON tool_approvals;
CREATE POLICY tool_approvals_select_org ON tool_approvals FOR SELECT USING (
    organization_id IN (SELECT organization_id FROM organization_members WHERE user_id = (SELECT auth.uid()) AND status = 'active'
                        AND (role IN ('owner', 'admin') OR tool_approvals.requested_by = (SELECT auth.uid())))
);
-- <<< tool approvals: policies

-- >>> tool approvals: grants
-- After the catch-all above: the browser roles only read the approvals queue.
REVOKE ALL ON TABLE tool_approvals FROM anon, authenticated;
GRANT SELECT ON TABLE tool_approvals TO authenticated;
-- <<< tool approvals: grants

INSERT INTO schema_migrations (version, description)
VALUES (107, 'Tool approvals: a person approves one exact call, and it runs once')
ON CONFLICT (version) DO NOTHING;

NOTIFY pgrst, 'reload schema';

COMMIT;
