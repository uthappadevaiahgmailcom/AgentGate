-- Roles, grants, RLS. This file is the security boundary: what each credential can
-- physically do. Prompts and validators are not part of it.

-- Roles are cluster-wide (they survive dropping the database), hence the guards.
-- NOLOGIN here; passwords are set outside migrations so no secret lives in git.
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'agent_runner') then
    create role agent_runner nologin;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'approver') then
    create role approver nologin;
  end if;
end $$;

grant usage on schema public to agent_runner, approver;

-- Postgres grants EXECUTE on every new function to PUBLIC. Without this revoke any
-- role, including agent_runner, could call approve_action().
revoke execute on all functions in schema public from public;

-- Supabase: PostgREST exposes schema public to anon/authenticated, and Supabase's
-- default privileges grant them everything on new objects. Strip it. Guarded so the
-- same migration runs on vanilla Postgres, where these roles do not exist.
do $$
declare
  r text;
begin
  foreach r in array array['anon', 'authenticated'] loop
    if exists (select 1 from pg_roles where rolname = r) then
      execute format('revoke all on all tables in schema public from %I', r);
      execute format('revoke all on all sequences in schema public from %I', r);
      execute format('revoke all on all functions in schema public from %I', r);
    end if;
  end loop;
end $$;

-- ---------- agent_runner: can record its own work and *request* approval ----------
grant select, insert on runs, steps, approvals to agent_runner;
-- Column-level: it may move its run's status, never rewrite what agent/input it was.
grant update (status, error, updated_at) on runs to agent_runner;
grant select on audit_log to agent_runner;
-- Deliberately nothing on `published`, and no EXECUTE on the decision functions.

-- ---------- approver: can read everything and decide, only through the functions ----------
grant select on runs, steps, approvals, published, audit_log to approver;
grant execute on function approve_action(uuid, text), reject_action(uuid, text),
                          revoke_published(uuid, text) to approver;

-- ---------- RLS: second lock behind the grants ----------
-- The SECURITY DEFINER functions/triggers run as the table owner, which bypasses RLS
-- (not FORCEd), so they are unaffected.
alter table runs      enable row level security;
alter table steps     enable row level security;
alter table approvals enable row level security;
alter table published enable row level security;
alter table audit_log enable row level security;

create policy agent_select on runs for select to agent_runner using (true);
create policy agent_insert on runs for insert to agent_runner with check (status = 'running');
-- The agent may only move a running run to running/awaiting/failed. It can never mark
-- its own run succeeded; only approve_action() does that.
create policy agent_update on runs for update to agent_runner
  using (status = 'running')
  with check (status in ('running', 'awaiting_approval', 'failed'));

create policy agent_select on steps for select to agent_runner using (true);
create policy agent_insert on steps for insert to agent_runner with check (true);

create policy agent_select on approvals for select to agent_runner using (true);
-- It can request, never pre-approve.
create policy agent_request on approvals for insert to agent_runner
  with check (status = 'pending' and decided_by is null and decided_at is null);

create policy agent_select on audit_log for select to agent_runner using (true);

-- No policy for agent_runner on `published`. With RLS on and no policy, every row is
-- invisible and every write is rejected, even if someone later grants INSERT by mistake.

create policy approver_select on runs      for select to approver using (true);
create policy approver_select on steps     for select to approver using (true);
create policy approver_select on approvals for select to approver using (true);
create policy approver_select on published for select to approver using (true);
create policy approver_select on audit_log for select to approver using (true);
