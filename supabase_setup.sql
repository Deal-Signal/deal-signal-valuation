-- Run this once in Supabase: SQL Editor -> New query -> paste -> Run
create table if not exists valuation_runs (
  id bigint generated always as identity primary key,
  created_at timestamptz not null default now(),
  contact_id text,
  inputs jsonb,
  raw_api_responses jsonb,
  result jsonb,
  write_status text,
  rentcast_called boolean not null default false
);

create index if not exists valuation_runs_created_idx on valuation_runs (created_at);

-- Only the server (secret key) may read or write. No public access.
alter table valuation_runs enable row level security;