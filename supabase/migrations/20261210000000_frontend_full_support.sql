-- Full frontend support: auth, workspaces, taxonomy, loans v2, payments v2, sharing, notifications, activity & snapshots

create table if not exists public.workspaces (
  id uuid not null default gen_random_uuid(),
  name text not null,
  owner_account_id uuid null,
  created_at timestamptz not null default now(),
  constraint workspaces_pkey primary key (id)
);

create table if not exists public.groups (
  id uuid not null default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id) on delete cascade,
  name text not null,
  description text not null default '',
  created_at timestamptz not null default now(),
  constraint groups_pkey primary key (id)
);

create table if not exists public.categories (
  id uuid not null default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id) on delete cascade,
  name text not null,
  description text null,
  created_at timestamptz not null default now(),
  constraint categories_pkey primary key (id)
);

alter table public.users
  add column if not exists workspace_id uuid null references public.workspaces(id) on delete cascade,
  add column if not exists document text null,
  add column if not exists phone text null,
  add column if not exists group_id uuid null references public.groups(id) on delete set null;

create table if not exists public.auth_accounts (
  id uuid not null default gen_random_uuid(),
  name text not null,
  email text not null unique,
  phone text not null default '',
  password_hash text not null,
  role text not null default 'admin',
  is_global_admin boolean not null default false,
  linked_entity_id uuid null references public.users(id) on delete set null,
  workspace_id uuid not null references public.workspaces(id) on delete cascade,
  status text not null default 'active',
  created_at timestamptz not null default now(),
  constraint auth_accounts_pkey primary key (id)
);

alter table public.auth_accounts
  add column if not exists is_global_admin boolean not null default false;

create table if not exists public.refresh_tokens (
  id uuid not null default gen_random_uuid(),
  account_id uuid not null references public.auth_accounts(id) on delete cascade,
  token_hash text not null unique,
  expires_at timestamptz not null,
  revoked_at timestamptz null,
  created_at timestamptz not null default now(),
  constraint refresh_tokens_pkey primary key (id)
);

create table if not exists public.account_requests (
  id uuid not null default gen_random_uuid(),
  name text not null,
  email text not null,
  phone text not null default '',
  password_hash text not null,
  status text not null default 'pending',
  approved_account_id uuid null references public.auth_accounts(id) on delete set null,
  requested_at timestamptz not null default now(),
  reviewed_at timestamptz null,
  constraint account_requests_pkey primary key (id)
);

alter table public.account_requests
  add column if not exists approved_account_id uuid null references public.auth_accounts(id) on delete set null;

create table if not exists public.workspace_members (
  id uuid not null default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id) on delete cascade,
  name text not null,
  email text not null,
  role text not null default 'editor',
  status text not null default 'pending',
  invited_at timestamptz not null default now(),
  constraint workspace_members_pkey primary key (id)
);

alter table public.loans
  alter column "loanRequestId" drop not null,
  add column if not exists workspace_id uuid null references public.workspaces(id) on delete cascade,
  add column if not exists code text null,
  add column if not exists title text null,
  add column if not exists entity_id uuid null references public.users(id) on delete restrict,
  add column if not exists group_id uuid null references public.groups(id) on delete set null,
  add column if not exists category_id uuid null references public.categories(id) on delete set null,
  add column if not exists interest_rate numeric not null default 0.00,
  add column if not exists modality text not null default 'installments',
  add column if not exists frequency text null,
  add column if not exists installments_count integer not null default 1,
  add column if not exists ui_status text not null default 'active',
  add column if not exists previous_status text null,
  add column if not exists archived_at text null,
  add column if not exists purge_at date null;

alter table public.installments
  add column if not exists number integer not null default 1,
  add column if not exists paid_amount numeric not null default 0.00,
  add column if not exists ui_status text not null default 'pending';

alter table public.payments
  alter column "installmentId" drop not null,
  add column if not exists workspace_id uuid null references public.workspaces(id) on delete cascade,
  add column if not exists loan_id uuid null references public.loans(id) on delete cascade,
  add column if not exists entity_id uuid null references public.users(id) on delete set null,
  add column if not exists code text null,
  add column if not exists method text not null default 'pix',
  add column if not exists status text not null default 'confirmed',
  add column if not exists receipt_name text null,
  add column if not exists receipt_url text null,
  add column if not exists review_notes text null,
  add column if not exists reported_at timestamptz not null default now();

create table if not exists public.share_links (
  id uuid not null default gen_random_uuid(),
  workspace_id uuid not null references public.workspaces(id) on delete cascade,
  token text not null unique,
  target_type text not null,
  target_id text not null,
  title text not null,
  permissions_json text not null,
  visibility_json text not null,
  pin_hash text null,
  pin_version integer not null default 1,
  failed_pin_attempts integer not null default 0,
  locked_until timestamptz null,
  expires_at date null,
  active boolean not null default true,
  access_count integer not null default 0,
  created_at timestamptz not null default now(),
  constraint share_links_pkey primary key (id)
);

alter table public.share_links
  add column if not exists pin_version integer not null default 1,
  add column if not exists failed_pin_attempts integer not null default 0,
  add column if not exists locked_until timestamptz null;

create table if not exists public.notifications (
  id uuid not null default gen_random_uuid(),
  workspace_id uuid null references public.workspaces(id) on delete cascade,
  type text not null,
  title text not null,
  description text not null,
  target_path text not null,
  read boolean not null default false,
  created_at timestamptz not null default now(),
  constraint notifications_pkey primary key (id)
);

create table if not exists public.activity_events (
  id uuid not null default gen_random_uuid(),
  workspace_id uuid null references public.workspaces(id) on delete cascade,
  subject_type text not null,
  subject_id text not null,
  title text not null,
  description text null,
  actor text not null default 'Administrador',
  type text not null default 'info',
  created_at timestamptz not null default now(),
  constraint activity_events_pkey primary key (id)
);

create table if not exists public.loan_snapshots (
  id uuid not null default gen_random_uuid(),
  loan_id uuid not null references public.loans(id) on delete cascade,
  saved_at timestamptz not null default now(),
  payload_json text not null,
  constraint loan_snapshots_pkey primary key (id)
);

update public.payments p
set loan_id = i."loanId"
from public.installments i
where p."installmentId" = i.id
  and p.loan_id is null;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'anon') then
    revoke all on table public.auth_accounts, public.account_requests, public.refresh_tokens from anon;
  end if;
  if exists (select 1 from pg_roles where rolname = 'authenticated') then
    revoke all on table public.auth_accounts, public.account_requests, public.refresh_tokens from authenticated;
  end if;
end $$;
