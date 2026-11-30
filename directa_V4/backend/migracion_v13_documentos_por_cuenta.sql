-- =====================================================================
-- DIRECTA v13 · Cada documento es privado de la cuenta que lo subió
-- Pegar completo en Supabase → SQL Editor → New query → Run.
-- Requiere v8 (columna subido_por) y, para el paso 1, v11 (auditoria_accesos). Se puede correr más de una vez.
--
-- Desde esta versión el backend muestra a cada cuenta SOLO los documentos que subió (subido_por).
-- Los documentos antiguos sin dueño (subido_por vacío) siguen visibles para toda su empresa hasta que
-- se les asigne uno. Esta migración les asigna dueño cuando se puede saber quién los subió.
-- =====================================================================

-- 0) Índice para listar los documentos de una cuenta -------------------------------------------
create index if not exists idx_documentos_empresa_dueno on public.documentos (empresa_rut, subido_por);

-- 1) Dueño según el registro de accesos (quién lo subió), si existe la tabla de la v11 ------------
do $$
begin
  if to_regclass('public.auditoria_accesos') is not null then
    update public.documentos d
       set subido_por = a.usuario_id
      from (
        select distinct on (document_id) document_id, usuario_id
          from public.auditoria_accesos
         where accion = 'subir' and resultado = 'permitido' and usuario_id is not null
         order by document_id, accedido_en
      ) a
     where d.subido_por is null
       and d.id = a.document_id
       and exists (select 1 from auth.users u where u.id = a.usuario_id);
  end if;
end $$;

-- 2) (Opcional) Asignar a una cuenta los documentos antiguos que sigan sin dueño -------------------
-- Cambia el correo y quita los "--" de las 3 líneas siguientes para correrlo:
-- update public.documentos
--    set subido_por = (select id from auth.users where email = 'correo@ejemplo.cl')
--  where subido_por is null;

-- Revisión -----------------------------------------------------------------
-- Documentos sin dueño (se ven en todas las cuentas de su empresa hasta asignarles uno):
select id, titulo, empresa_rut, creado_en from public.documentos where subido_por is null order by creado_en;
-- Cuántos documentos tiene cada cuenta:
select u.email, count(*) as documentos
  from public.documentos d join auth.users u on u.id = d.subido_por
 group by u.email order by u.email;
