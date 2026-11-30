# -*- coding: utf-8 -*-
"""Guardado de las tablas nuevas de la versión 3 (valoraciones, lecciones y perfiles de tono).

Si la tabla existe en Supabase se usa Supabase. Si no existe (todavía no se corrió base_de_datos.sql completo),
se guarda en un archivo JSON local para que nada falle. OJO: en Render gratis ese archivo se borra en
cada despliegue o reinicio, por eso /api/estado avisa dónde se está guardando.
"""
import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone

CARPETA_LOCAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "datos_locales")

# Tablas con datos de cada empresa y la columna que guarda la empresa (migracion_v12). La empresa sale
# SIEMPRE de la sesión (seguridad.EMPRESA_ACTUAL), nunca de lo que envía la app.
COLUMNA_EMPRESA = {"valoraciones": "empresa_rut", "lecciones": "empresa_rut", "perfiles_tono": "empresa"}
_COLUMNA_OK = {}         # tabla -> (momento, True/False)
_LOCK = threading.RLock()
_DETECCION = {}          # tabla -> (momento, "supabase" | "local", error)
TTL_DETECCION = 300


def ahora_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ruta(tabla):
    return os.path.join(CARPETA_LOCAL, f"{tabla}.json")


def _leer_local(tabla):
    try:
        with open(_ruta(tabla), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except FileNotFoundError:
        return []
    except Exception as e:  # noqa: BLE001
        print(f"[PERSISTENCIA] No se pudo leer {tabla} local: {e}", flush=True)
        return []


def _escribir_local(tabla, filas):
    os.makedirs(CARPETA_LOCAL, exist_ok=True)
    tmp = _ruta(tabla) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(filas, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _ruta(tabla))


def _empresa_actual():
    try:
        import seguridad
        return seguridad.EMPRESA_ACTUAL.get()
    except Exception:  # noqa: BLE001
        return None


class Tabla:
    """Operaciones mínimas: insertar, listar con filtros de igualdad, obtener, actualizar y borrar por id.

    En las tablas de COLUMNA_EMPRESA cada operación queda limitada a la empresa de la sesión: al insertar
    se guarda la empresa y al leer, actualizar o borrar solo se ven sus filas. Sin empresa en la sesión
    no se ve nada (falla cerrado)."""

    def __init__(self, get_sb, nombre):
        self.get_sb = get_sb
        self.nombre = nombre
        self.columna_empresa = COLUMNA_EMPRESA.get(nombre)

    def _columna_disponible(self):
        """True si la columna de empresa existe (en Supabase, después de migracion_v12; local, siempre)."""
        if not self.columna_empresa:
            return False
        sb = self._sb()
        if sb is None:
            return True
        hit = _COLUMNA_OK.get(self.nombre)
        if hit and time.time() - hit[0] < TTL_DETECCION:
            return hit[1]
        ok = True
        try:
            sb.table(self.nombre).select(self.columna_empresa).limit(1).execute()
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"[PERSISTENCIA] {self.nombre} no tiene la columna {self.columna_empresa} ({str(e)[:120]}): "
                  "corre migracion_v12_empresa_y_compromisos.sql para separar estos datos por empresa.", flush=True)
        _COLUMNA_OK[self.nombre] = (time.time(), ok)
        return ok

    def _filtro_empresa(self):
        """None: sin filtro (tabla común o columna aún no creada). "" : sin empresa en la sesión. Si no, el RUT."""
        if not self._columna_disponible():
            return None
        return _empresa_actual() or ""

    # -- dónde se guarda
    def destino(self, forzar=False):
        hit = _DETECCION.get(self.nombre)
        if hit and not forzar and time.time() - hit[0] < TTL_DETECCION:
            return hit[1]
        destino, error = "local", None
        try:
            sb = self.get_sb() if self.get_sb else None
            if sb is not None:
                sb.table(self.nombre).select("id").limit(1).execute()
                destino = "supabase"
        except Exception as e:  # noqa: BLE001
            error = str(e)[:200]
        _DETECCION[self.nombre] = (time.time(), destino, error)
        return destino

    def _sb(self):
        return self.get_sb() if self.destino() == "supabase" else None

    # -- operaciones
    def insertar(self, fila):
        fila = dict(fila)
        empresa = self._filtro_empresa()
        if empresa is not None:
            fila[self.columna_empresa] = empresa or None
        fila.setdefault("id", str(uuid.uuid4()))
        fila.setdefault("creado_en", ahora_iso())
        sb = self._sb()
        if sb is not None:
            try:
                r = sb.table(self.nombre).insert(fila).execute()
                return (r.data or [fila])[0]
            except Exception as e:  # noqa: BLE001
                print(f"[PERSISTENCIA] Supabase falló al insertar en {self.nombre}; se guarda local: {e}", flush=True)
        with _LOCK:
            filas = _leer_local(self.nombre)
            filas.append(fila)
            _escribir_local(self.nombre, filas)
        return fila

    def listar(self, limite=1000, orden="creado_en", desc=True, **iguales):
        empresa = self._filtro_empresa()
        if empresa == "":
            return []
        if empresa is not None:
            iguales[self.columna_empresa] = empresa  # reemplaza cualquier empresa que venga de la app
        sb = self._sb()
        if sb is not None:
            try:
                q = sb.table(self.nombre).select("*")
                for k, v in iguales.items():
                    if v is not None:
                        q = q.eq(k, v)
                r = q.order(orden, desc=desc).limit(limite).execute()
                return r.data or []
            except Exception as e:  # noqa: BLE001
                print(f"[PERSISTENCIA] Supabase falló al leer {self.nombre}; se usa lo local: {e}", flush=True)
        with _LOCK:
            filas = [f for f in _leer_local(self.nombre)
                     if all(v is None or str(f.get(k)) == str(v) for k, v in iguales.items())]
        filas.sort(key=lambda f: str(f.get(orden) or ""), reverse=desc)
        return filas[:limite]

    def obtener(self, id_):
        filas = self.listar(limite=1, id=id_)
        return filas[0] if filas else None

    def actualizar(self, id_, cambios):
        cambios = dict(cambios)
        if self.columna_empresa:
            cambios.pop(self.columna_empresa, None)  # la empresa de una fila no se cambia
            if self._filtro_empresa() is not None and self.obtener(id_) is None:
                return None  # no existe o es de otra empresa
        sb = self._sb()
        if sb is not None:
            try:
                r = sb.table(self.nombre).update(cambios).eq("id", id_).execute()
                return (r.data or [None])[0]
            except Exception as e:  # noqa: BLE001
                print(f"[PERSISTENCIA] Supabase falló al actualizar {self.nombre}: {e}", flush=True)
        with _LOCK:
            filas = _leer_local(self.nombre)
            out = None
            for f in filas:
                if str(f.get("id")) == str(id_):
                    f.update(cambios)
                    out = f
            _escribir_local(self.nombre, filas)
        return out

    def borrar(self, id_):
        if self._filtro_empresa() is not None and self.obtener(id_) is None:
            return False  # no existe o es de otra empresa
        sb = self._sb()
        if sb is not None:
            try:
                sb.table(self.nombre).delete().eq("id", id_).execute()
                return True
            except Exception as e:  # noqa: BLE001
                print(f"[PERSISTENCIA] Supabase falló al borrar en {self.nombre}: {e}", flush=True)
        with _LOCK:
            filas = _leer_local(self.nombre)
            _escribir_local(self.nombre, [f for f in filas if str(f.get("id")) != str(id_)])
        return True


def estado(get_sb, tablas=("valoraciones", "lecciones", "perfiles_tono")):
    out = {}
    for t in tablas:
        destino = Tabla(get_sb, t).destino(forzar=True)
        out[t] = destino
    out["aviso"] = ("" if all(out[t] == "supabase" for t in tablas) else
                    "Algunas tablas se guardan en un archivo local del servidor, que en Render se borra al reiniciar. "
                    "Corre backend/base_de_datos.sql en Supabase para guardarlas de forma permanente.")
    return out
