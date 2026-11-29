-- =====================================================================
-- DIRECTA v10 · Tablas completas y búsqueda por palabras exactas
-- Pegar completo en Supabase → SQL Editor → New query → Run.
-- Requiere haber corrido antes v8 y v9. Se puede correr más de una vez.
--
-- Qué agrega:
--  * document_tablas: cada tabla del documento completa (título, página, encabezado y filas).
--    El chat y el verificador la usan entera aunque en la búsqueda se haya partido en trozos.
--  * Búsqueda por palabras exactas (cifras, años, siglas, nombres) en document_chunks, que se
--    combina con la búsqueda por significado. Indexa también los documentos ya subidos.
--  * Ambas cosas las usa solo el backend (clave de servicio), igual que el resto desde la v8.
-- Si esta migración no se corre, el backend sigue funcionando como antes.
-- =====================================================================

-- 1) Tablas completas ----------------------------------------------------------------------
create table if not exists public.document_tablas (
  id uuid primary key default gen_random_uuid(),
  document_id text not null references public.documentos(id) on delete cascade,
  page_number integer,
  orden integer not null default 0,
  titulo text not null default '',
  encabezado jsonb not null default '[]'::jsonb,
  filas jsonb not null default '[]'::jsonb,
  markdown text not null,
  creado_en timestamptz not null default now()
);

create index if not exists idx_document_tablas_doc_pagina on public.document_tablas (document_id, page_number);

alter table public.document_tablas enable row level security;
revoke all on public.document_tablas from anon, authenticated;
grant all on public.document_tablas to service_role;

-- 2) Configuración de búsqueda en español que ignora tildes ("variación" = "variacion") --------
create schema if not exists extensions;
create extension if not exists unaccent with schema extensions;

do $$
declare esquema text;
begin
  select n.nspname into esquema
  from pg_ts_dict d join pg_namespace n on n.oid = d.dictnamespace
  where d.dictname = 'unaccent'
  limit 1;
  if not exists (select 1 from pg_ts_config c join pg_namespace n on n.oid = c.cfgnamespace
                 where c.cfgname = 'directa_es' and n.nspname = 'public') then
    execute 'create text search configuration public.directa_es (copy = pg_catalog.spanish)';
    execute format('alter text search configuration public.directa_es '
                   'alter mapping for hword, hword_part, word with %I.unaccent, spanish_stem', esquema);
  end if;
end $$;

-- 3) Índice de palabras de cada fragmento (se calcula solo, también para los ya guardados) ----
alter table public.document_chunks
  add column if not exists busqueda tsvector
  generated always as (to_tsvector('public.directa_es'::regconfig, coalesce(content, ''))) stored;

create index if not exists idx_document_chunks_busqueda on public.document_chunks using gin (busqueda);

-- 4) Búsqueda por palabras: basta con que aparezca alguna; primero los que tienen más -----------
create or replace function public.buscar_chunks_texto(p_document_id text, p_consulta text, p_limite integer default 8)
returns table (id uuid, content text, page_number integer, rango real)
language sql
stable
set search_path = public, pg_catalog
as $$
  with q as (
    select nullif(replace(plainto_tsquery('public.directa_es'::regconfig, coalesce(p_consulta, ''))::text,
                          '&', '|'), '')::tsquery as consulta
  )
  select dc.id, dc.content, dc.page_number, ts_rank_cd(dc.busqueda, q.consulta) as rango
  from public.document_chunks dc, q
  where q.consulta is not null
    and dc.document_id = p_document_id
    and dc.busqueda @@ q.consulta
  order by rango desc
  limit greatest(1, least(coalesce(p_limite, 8), 50));
$$;

revoke execute on function public.buscar_chunks_texto(text, text, integer) from public, anon, authenticated;
grant execute on function public.buscar_chunks_texto(text, text, integer) to service_role;

-- Revisión -----------------------------------------------------------------
-- a) Debe devolver 0 filas: la tabla nueva no tiene políticas abiertas.
select tablename, policyname from pg_policies where schemaname = 'public' and tablename = 'document_tablas';
-- b) Fragmentos indexados para la búsqueda por palabras (deben ser todos).
select count(*) filter (where busqueda is not null) as indexados, count(*) as total from public.document_chunks;
-- c) Prueba: cambia el id por uno de tus documentos y una palabra que aparezca en él.
-- select page_number, rango, left(content, 80) from public.buscar_chunks_texto('ID-DEL-DOCUMENTO', 'EBITDA 2025');
