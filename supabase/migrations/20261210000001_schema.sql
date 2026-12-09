-- agent-gate schema: tables, immutability triggers, audit triggers, human decision functions.
-- Privileges live in the next migration; this file only defines shape and invariants.

create table runs (
  id            uuid primary key default gen_random_uuid(),
  agent         text not null,
  agent_version text not null,
  input         jsonb not null default '{}',
  status        text not null default 'running'
                check (status in ('running', 'awaiting_approval', 'succeeded', 'failed', 'rejected')),
  error         text,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now()
);

-- One row per *completed* step. A row only exists once the step finished, so on resume
-- "what happened" is exactly "what is in this table". Never updated, never deleted.
create table steps (
  run_id     uuid not null references runs,
  seq        int  not null check (seq >= 0),
  kind       text not null check (kind in ('llm', 'tool')),
  input      jsonb not null,
  output     jsonb not null,
  created_at timestamptz not null default now(),
  primary key (run_id, seq)
);

create table approvals (
  id             uuid primary key default gen_random_uuid(),
  run_id         uuid not null references runs,
  action         text not null check (action in ('publish_post')),
  payload        jsonb not null,
  -- Set by trigger, never by the caller: the hash names *this exact draft*.
  payload_sha256 text not null,
  status         text not null default 'pending' check (status in ('pending', 'approved', 'rejected')),
  decided_by     text,
  decided_at     timestamptz,
  created_at     timestamptz not null default now(),
  -- Re-requesting the same draft after a crash is a no-op (ON CONFLICT DO NOTHING).
  unique (run_id, payload_sha256)
);

-- What humans approved. Content is immutable; rollback is revoked_at, never delete.
create table published (
  id          uuid primary key default gen_random_uuid(),
  approval_id uuid not null unique references approvals,
  run_id      uuid not null references runs,
  title       text not null,
  body        jsonb not null,
  approved_by text not null,
  created_at  timestamptz not null default now(),
  revoked_at  timestamptz,
  revoked_by  text
);

create table audit_log (
  id         bigint generated always as identity primary key,
  at         timestamptz not null default now(),
  actor      text not null,
  event      text not null,
  run_id     uuid,
  subject_id text,
  detail     jsonb not null default '{}'
);

-- ---------- immutability ----------

create function deny_change() returns trigger language plpgsql as $$
begin
  raise exception '% on % is not allowed (append-only)', tg_op, tg_table_name;
end $$;

create trigger steps_immutable before update or delete on steps
  for each row execute function deny_change();
create trigger steps_no_truncate before truncate on steps
  for each statement execute function deny_change();

create trigger audit_immutable before update or delete on audit_log
  for each row execute function deny_change();
create trigger audit_no_truncate before truncate on audit_log
  for each statement execute function deny_change();

create trigger approvals_no_delete before delete on approvals
  for each row execute function deny_change();

create trigger published_no_delete before delete on published
  for each row execute function deny_change();
create trigger published_no_truncate before truncate on published
  for each statement execute function deny_change();

create function approvals_guard() returns trigger language plpgsql as $$
begin
  if tg_op = 'INSERT' then
    -- BEFORE triggers run before ON CONFLICT is checked, so the dedupe key is always
    -- computed here, whatever the caller sent.
    new.payload_sha256 := encode(sha256(convert_to(new.payload::text, 'UTF8')), 'hex');
    return new;
  end if;
  if new.id <> old.id or new.run_id <> old.run_id or new.action <> old.action
     or new.payload <> old.payload or new.payload_sha256 <> old.payload_sha256 then
    raise exception 'approval % : id/run_id/action/payload are immutable', old.id;
  end if;
  if old.status <> 'pending' then
    raise exception 'approval % is already %', old.id, old.status;
  end if;
  return new;
end $$;

create trigger approvals_guard before insert or update on approvals
  for each row execute function approvals_guard();

create function published_guard() returns trigger language plpgsql as $$
begin
  -- Only the revoke columns may change, and only once.
  if (to_jsonb(new) - 'revoked_at' - 'revoked_by') <> (to_jsonb(old) - 'revoked_at' - 'revoked_by') then
    raise exception 'published % content is immutable', old.id;
  end if;
  if old.revoked_at is not null then
    raise exception 'published % is already revoked', old.id;
  end if;
  return new;
end $$;

create trigger published_guard before update on published
  for each row execute function published_guard();

-- ---------- audit ----------

-- SECURITY DEFINER so it can write audit_log, which no runtime role may write.
-- Actor is session_user (the role that logged in), not a GUC: a caller can SET a GUC
-- to anything, but cannot change who it authenticated as. session_user is unchanged
-- inside SECURITY DEFINER, unlike current_user.
create function audit_row() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  j jsonb := to_jsonb(new);
begin
  insert into audit_log (actor, event, run_id, subject_id, detail)
  values (
    session_user,
    tg_table_name || '.' || lower(tg_op),
    case when tg_table_name = 'runs' then (j->>'id')::uuid else (j->>'run_id')::uuid end,
    coalesce(j->>'id', j->>'seq'),
    -- Blobs stay out of the audit row; the source tables keep them immutably.
    j - 'input' - 'output' - 'payload' - 'body'
  );
  return null;
end $$;

create trigger runs_audit after insert or update on runs
  for each row execute function audit_row();
create trigger steps_audit after insert on steps
  for each row execute function audit_row();
create trigger approvals_audit after insert or update on approvals
  for each row execute function audit_row();
create trigger published_audit after insert or update on published
  for each row execute function audit_row();

-- ---------- human decisions ----------
-- The only path into `published`. SECURITY DEFINER (runs as the table owner), so
-- callers need EXECUTE on the function, not write grants on the tables.
-- p_actor is the human's name; the DB role that called is recorded alongside it.

create function approve_action(p_approval uuid, p_actor text) returns uuid
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  a approvals;
  pub_id uuid;
begin
  if coalesce(trim(p_actor), '') = '' then
    raise exception 'actor is required';
  end if;
  -- Lock so two approvers racing cannot both publish.
  select * into a from approvals where id = p_approval for update;
  if not found then
    raise exception 'approval % not found', p_approval;
  end if;
  if a.status <> 'pending' then
    raise exception 'approval % is %, not pending', a.id, a.status;
  end if;

  insert into published (approval_id, run_id, title, body, approved_by)
  values (a.id, a.run_id, a.payload->>'title', a.payload, p_actor)
  returning id into pub_id;

  update approvals set status = 'approved', decided_by = p_actor, decided_at = now() where id = a.id;
  update runs set status = 'succeeded', updated_at = now() where id = a.run_id;

  insert into audit_log (actor, event, run_id, subject_id, detail)
  values (p_actor, 'human.approved', a.run_id, a.id::text,
          jsonb_build_object('db_role', session_user, 'published_id', pub_id));
  return pub_id;
end $$;

create function reject_action(p_approval uuid, p_actor text) returns void
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  a approvals;
begin
  if coalesce(trim(p_actor), '') = '' then
    raise exception 'actor is required';
  end if;
  select * into a from approvals where id = p_approval for update;
  if not found then
    raise exception 'approval % not found', p_approval;
  end if;
  if a.status <> 'pending' then
    raise exception 'approval % is %, not pending', a.id, a.status;
  end if;

  update approvals set status = 'rejected', decided_by = p_actor, decided_at = now() where id = a.id;
  update runs set status = 'rejected', updated_at = now() where id = a.run_id;

  insert into audit_log (actor, event, run_id, subject_id, detail)
  values (p_actor, 'human.rejected', a.run_id, a.id::text, jsonb_build_object('db_role', session_user));
end $$;

create function revoke_published(p_published uuid, p_actor text) returns void
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  p published;
begin
  if coalesce(trim(p_actor), '') = '' then
    raise exception 'actor is required';
  end if;
  select * into p from published where id = p_published for update;
  if not found then
    raise exception 'published % not found', p_published;
  end if;
  if p.revoked_at is not null then
    raise exception 'published % is already revoked', p.id;
  end if;

  update published set revoked_at = now(), revoked_by = p_actor where id = p.id;

  insert into audit_log (actor, event, run_id, subject_id, detail)
  values (p_actor, 'human.revoked', p.run_id, p.id::text, jsonb_build_object('db_role', session_user));
end $$;
