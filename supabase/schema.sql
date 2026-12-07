-- TrailTrain preference memory (Supabase / Postgres). Run in the Supabase SQL Editor; safe to run again.
-- Only the TrailTrain server reads and writes these tables, with SUPABASE_SECRET_KEY.
-- Row Level Security is on with no policies, so the public (anon) API key cannot read or write them.

create table if not exists public.tt_users (
  id uuid primary key,                          -- anonymous ID from the tt_uid cookie (random UUID)
  prefs jsonb not null default '{}'::jsonb,     -- {origin, length, unit}, validated by the server
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists public.tt_searches (
  id bigint generated always as identity primary key,
  user_id uuid not null references public.tt_users(id) on delete cascade,  -- "Forget me" deletes these too
  text text not null check (char_length(text) <= 500),
  origin text, length text, trip_date date,
  created_at timestamptz not null default now()
);
create index if not exists tt_searches_user_recent on public.tt_searches (user_id, created_at desc);

alter table public.tt_users enable row level security;
alter table public.tt_searches enable row level security;

-- Check: both rows should say relrowsecurity = true
select relname, relrowsecurity from pg_class where relname in ('tt_users', 'tt_searches');
