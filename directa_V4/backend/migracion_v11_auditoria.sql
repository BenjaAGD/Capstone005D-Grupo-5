-- =====================================================================
-- DIRECTA v11 · Auditoría de accesos a documentos
-- Pegar completo en Supabase → SQL Editor → New query → Run.
-- Requiere haber corrido antes v8 (y v9, v10). Se puede correr más de una vez.
--
-- Qué agrega:
--  * auditoria_accesos: quién (usuario y empresa), qué documento, qué acción, cuándo y con qué
--    resultado (permitido, denegado o error). La escribe el backend (seguridad.py) en cada acceso a
--    un documento, también los rechazados y los intentos sin sesión.
--  * No guarda tokens, contraseñas, preguntas ni contenido de los documentos.
--  * Solo el backend (clave de servicio) puede insertar y leer; nadie puede modificar ni borrar
--    registros (ni siquiera el backend): lo impide un trigger.
--  * Sin llave foránea al documento: el registro se conserva aunque el documento se elimine.
-- Si esta migración no se corre, el backend sigue funcionando y solo avisa en el registro.
-- =====================================================================

create table if not exists public.auditoria_accesos (
  id bigint generated always as identity primary key,
  accedido_en timestamptz not null default now(),
  usuario_id uuid,
  empresa_rut text,
  document_id text,
  accion text not null,
  metodo text not null,
  ruta text not null,
  resultado text not null check (resultado in ('permitido', 'denegado', 'error')),
  codigo_http integer
);

create index if not exists idx_auditoria_empresa_fecha on public.auditoria_accesos (empresa_rut, accedido_en desc);
create index if not exists idx_auditoria_documento_fecha on public.auditoria_accesos (document_id, accedido_en desc);
create index if not exists idx_auditoria_usuario_fecha on public.auditoria_accesos (usuario_id, accedido_en desc);

-- Solo el backend: la app (anon / authenticated) no la ve. El backend solo inserta y lee.
alter table public.auditoria_accesos enable row level security;
revoke all on public.auditoria_accesos from anon, authenticated;
revoke all on public.auditoria_accesos from service_role;
grant select, insert on public.auditoria_accesos to service_role;

-- Nadie modifica ni borra registros (tampoco con la clave de servicio).
create or replace function public.directa_auditoria_inmutable()
returns trigger
language plpgsql
set search_path = public, pg_catalog
as $$
begin
  raise exception 'El registro de auditoría no se puede modificar ni borrar.';
end;
$$;

revoke execute on function public.directa_auditoria_inmutable() from public, anon, authenticated;

drop trigger if exists auditoria_sin_cambios on public.auditoria_accesos;
create trigger auditoria_sin_cambios
  before update or delete on public.auditoria_accesos
  for each row execute function public.directa_auditoria_inmutable();

drop trigger if exists auditoria_sin_vaciar on public.auditoria_accesos;
create trigger auditoria_sin_vaciar
  before truncate on public.auditoria_accesos
  for each statement execute function public.directa_auditoria_inmutable();

-- Revisión -----------------------------------------------------------------
-- a) Debe devolver 0 filas: la tabla no tiene políticas abiertas.
select tablename, policyname from pg_policies where schemaname = 'public' and tablename = 'auditoria_accesos';
-- b) Permisos (deben ser: anon f, authenticated f, servicio inserta t, servicio modifica f).
select has_table_privilege('anon', 'public.auditoria_accesos', 'select') as anon_lee,
       has_table_privilege('authenticated', 'public.auditoria_accesos', 'select') as autenticado_lee,
       has_table_privilege('service_role', 'public.auditoria_accesos', 'insert') as servicio_inserta,
       has_table_privilege('service_role', 'public.auditoria_accesos', 'update') as servicio_modifica;
-- c) Últimos accesos (después de usar la app un rato):
-- select accedido_en, empresa_rut, document_id, accion, resultado from public.auditoria_accesos order by accedido_en desc limit 20;
