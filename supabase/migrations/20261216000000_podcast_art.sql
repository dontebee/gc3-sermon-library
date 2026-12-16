-- Monday Morning Manna episode pictures in PD's Graphics Pack theme (PD, Dec 16 2026: "Yes, make all 24").
-- square_path: 3000x3000 feed episode art; wide_path: 1280x720 replay thumbnail. Paths are in the public podcast bucket.
create table if not exists public.podcast_art (
  video_id text primary key,
  square_path text not null,
  wide_path text,
  title text,
  made_at timestamptz not null default now()
);
alter table public.podcast_art enable row level security;
comment on table public.podcast_art is 'MMM episode art made by mmm_pack_art.py; read by the Hub''s podcast feed. Service role only.';
