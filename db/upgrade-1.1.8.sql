-- Oxy 1.1.8, for a database that already ran db/schema.sql (a fresh stack gets this from schema.sql).
-- A database older than 1.1.7 runs db/upgrade-1.1.7.sql first. Run this as the database's owner:
--   docker compose exec -T postgres psql -U postgres -d oxy -v ON_ERROR_STOP=1 < db/upgrade-1.1.8.sql
-- It is one transaction, it changes two row-security policies and no data, and running it twice
-- changes nothing more. Each policy below is the one in db/schema.sql (tests/test_mcp_access.py
-- keeps them equal).

BEGIN;

DROP POLICY IF EXISTS tools_insert_org ON tools;
CREATE POLICY tools_insert_org ON tools FOR INSERT WITH CHECK (
    is_public IS NOT TRUE AND
    organization_id IN (SELECT organization_id FROM organization_members WHERE user_id = (SELECT auth.uid()) AND role IN ('owner', 'admin') AND status = 'active')
);

DROP POLICY IF EXISTS tools_update_org ON tools;
CREATE POLICY tools_update_org ON tools FOR UPDATE USING (
    organization_id IN (SELECT organization_id FROM organization_members WHERE user_id = (SELECT auth.uid()) AND role IN ('owner', 'admin') AND status = 'active')
) WITH CHECK (
    is_public IS NOT TRUE AND
    organization_id IN (SELECT organization_id FROM organization_members WHERE user_id = (SELECT auth.uid()) AND role IN ('owner', 'admin') AND status = 'active')
);

COMMIT;
