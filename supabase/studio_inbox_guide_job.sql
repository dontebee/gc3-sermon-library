-- Let the series guide job file one-off guides in the Studio Inbox.
--
-- series_guides.py inserts its one-off PDFs (a Sunday message that is in no
-- series) into studio_inbox with source = 'guide-job', but the table was
-- created on 2026-08-31 allowing only 'upload' and 'drive'. Every scheduled
-- run that met a one-off failed on studio_inbox_source_check from Nov 2026
-- until this widened the list. Adding a value changes no existing row.
alter table public.studio_inbox drop constraint if exists studio_inbox_source_check;
alter table public.studio_inbox add constraint studio_inbox_source_check
  check (source in ('upload', 'drive', 'guide-job'));
