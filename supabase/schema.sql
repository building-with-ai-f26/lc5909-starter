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

-- Trips the user said they are going on, and their reviews after the trip (prototype, Dec 7).
create table if not exists public.tt_trips (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.tt_users(id) on delete cascade,
  place_name text not null check (char_length(place_name) <= 120),
  place_key text not null,                      -- lowercased name, to group reviews of the same place
  trip_date date not null,
  plan jsonb not null default '{}'::jsonb,      -- what TrailTrain promised: trains, leave by, hours, cost
  created_at timestamptz not null default now()
);
create index if not exists tt_trips_user on public.tt_trips (user_id, created_at desc);

create table if not exists public.tt_reviews (
  id bigint generated always as identity primary key,
  trip_id uuid not null unique references public.tt_trips(id) on delete cascade,
  user_id uuid not null references public.tt_users(id) on delete cascade,
  place_key text not null,
  answers jsonb not null,                       -- trains / open / leave_by / cost, validated by the server
  match smallint not null check (match between 1 and 5),
  overall smallint not null check (overall between 1 and 5),
  text text not null default '' check (char_length(text) <= 1000),
  public boolean not null default false,        -- shown to other users only if the reviewer ticked "share"
  created_at timestamptz not null default now()
);
create index if not exists tt_reviews_place on public.tt_reviews (place_key, created_at desc);

alter table public.tt_trips enable row level security;
alter table public.tt_reviews enable row level security;

-- Check: every row should say relrowsecurity = true
select relname, relrowsecurity from pg_class where relname in ('tt_users', 'tt_searches', 'tt_trips', 'tt_reviews');
