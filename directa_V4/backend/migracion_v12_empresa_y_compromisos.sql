-- =====================================================================
-- DIRECTA v12 · Aprendizaje y tono separados por empresa + plan de acción compartido
-- Pegar completo en Supabase → SQL Editor → New query → Run.
-- Requiere haber corrido antes v8 (y v9, v10, v11). Se puede correr más de una vez.
--
-- Qué corrige / agrega:
--  * valoraciones y lecciones no guardaban la empresa: el resumen de 👍/👎 y las lecciones de una
--    empresa se mezclaban con las de otra. Ahora tienen empresa_rut y el backend filtra por la empresa
--    de la sesión (nunca por lo que envía la app).
--  * perfiles_tono usaba un único perfil "principal" para todas las empresas: ahora la columna empresa
--    guarda el RUT de la empresa dueña.
--  * plan_acciones: responsable, fecha límite y estado de cada acción del Dashboard, por empresa y
--    documento, para que se vean en cualquier teléfono de la empresa (antes solo en el teléfono).
--
-- Datos anteriores:
--  * valoraciones con documento: toman la empresa del documento.
--  * lecciones, valoraciones sin documento y perfiles "principal": si hay UNA sola empresa activa se
--    asignan a ella; si hay varias quedan sin empresa (ocultas) para no mostrarlas a quien no corresponde.
-- =====================================================================

-- 1) Empresa en valoraciones y lecciones ---------------------------------------------------
alter table public.valoraciones add column if not exists empresa_rut text;
alter table public.lecciones    add column if not exists empresa_rut text;
create index if not exists idx_valoraciones_empresa on public.valoraciones (empresa_rut, agente);
create index if not exists idx_lecciones_empresa    on public.lecciones (empresa_rut, agente, estado);

update public.valoraciones v
   set empresa_rut = d.empresa_rut
  from public.documentos d
 where v.empresa_rut is null and v.document_id = d.id and d.empresa_rut is not null;

do $$
declare unica text;
begin
  if (select count(*) from public.empresas_autorizadas where activa) = 1 then
    select rut into unica from public.empresas_autorizadas where activa limit 1;
    update public.valoraciones  set empresa_rut = unica where empresa_rut is null;
    update public.lecciones     set empresa_rut = unica where empresa_rut is null;
    update public.perfiles_tono set empresa = unica where empresa = 'principal';
  end if;
end $$;

-- 2) Plan de acción compartido por la empresa --------------------------------------------
create table if not exists public.plan_acciones (
  id uuid primary key default gen_random_uuid(),
  empresa_rut text not null,
  document_id text not null references public.documentos(id) on delete cascade,
  recomendacion_id text not null,
  responsable text not null default '',
  fecha_limite date,
  estado text not null default 'pendiente' check (estado in ('pendiente', 'curso', 'hecho')),
  actualizado_por uuid,
  actualizado_en timestamptz not null default now(),
  unique (document_id, recomendacion_id)
);
create index if not exists idx_plan_acciones_empresa on public.plan_acciones (empresa_rut, document_id);

-- 3) Solo el backend (igual que el resto desde la v8) --------------------------------------
do $$
declare t text;
begin
  foreach t in array array['valoraciones', 'lecciones', 'perfiles_tono', 'plan_acciones'] loop
    if to_regclass('public.' || t) is not null then
      execute format('alter table public.%I enable row level security', t);
      execute format('revoke all on public.%I from anon, authenticated', t);
      execute format('grant all on public.%I to service_role', t);
    end if;
  end loop;
end $$;

-- Revisión -----------------------------------------------------------------
-- a) Debe devolver 0 filas: ninguna de estas tablas tiene políticas abiertas.
select tablename, policyname from pg_policies
where schemaname = 'public' and tablename in ('valoraciones', 'lecciones', 'perfiles_tono', 'plan_acciones');
-- b) Filas sin empresa (quedan ocultas; normal solo si hay varias empresas activas).
select 'valoraciones' as tabla, count(*) filter (where empresa_rut is null) as sin_empresa, count(*) as total from public.valoraciones
union all select 'lecciones', count(*) filter (where empresa_rut is null), count(*) from public.lecciones
union all select 'perfiles_tono', count(*) filter (where empresa = 'principal'), count(*) from public.perfiles_tono;
