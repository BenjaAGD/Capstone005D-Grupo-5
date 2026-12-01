# -*- coding: utf-8 -*-
"""Seguridad del backend DIRECTA: sesión obligatoria y documentos con dueño (empresa).

Qué hace:
  1. Todas las rutas /api/* exigen `Authorization: Bearer <token de Supabase>`. Sin token válido: 401.
     "/" (el ping de la app) y las rutas que no empiezan con /api/ siguen abiertas.
  2. La empresa de la persona sale de `app_metadata.rut_empresa` (el usuario NO puede editarlo; lo copia
     un trigger de la base al crear la cuenta, ver migracion_v8). Debe estar activa en empresas_autorizadas.
  3. Si la petición menciona un documento (en la ruta, la consulta o el cuerpo) que pertenece a otra
     empresa o que subió OTRA cuenta, responde 404 como si no existiera. Cada documento es privado de la
     cuenta que lo subió (columna subido_por); los antiguos sin dueño siguen visibles para su empresa.
  4. El cliente de Supabase que usa el resto del código ([ClienteEmpresa]) filtra automáticamente la
     tabla `documentos` por la empresa de la petición y marca con ella los documentos nuevos. Así los
     listados y las memorias por año solo ven documentos propios, sin tocar cada ruta.
  5. Cada acceso a un documento (permitido, denegado o con error, también sin sesión) queda en la tabla
     auditoria_accesos (migracion_v11): quién, qué documento, qué acción, cuándo y con qué resultado.

Requiere SUPABASE_SERVICE_ROLE_KEY (solo en el servidor, nunca en la app).
"""
import contextvars
import hashlib
import json
import os
import queue
import re
import threading
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

# Empresa y usuario de la petición en curso (los hilos que se crean durante la petición los heredan).
EMPRESA_ACTUAL = contextvars.ContextVar("directa_empresa_rut", default=None)
USUARIO_ACTUAL = contextvars.ContextVar("directa_usuario_id", default=None)

_VIGENCIA_SESION = 60       # segundos que se recuerda un token ya validado
_VIGENCIA_EMPRESA = 300     # segundos que se recuerda que una empresa está activa
_VIGENCIA_PROPIEDAD = 30    # segundos que se recuerda que un documento es de la empresa
_BYTES_A_REVISAR = 256 * 1024


def rut_normal(rut):
    """'76.123.456-0' → '76123456-0' (igual que public.directa_rut_normal en la base)."""
    limpio = re.sub(r"[^0-9kK]", "", str(rut or "")).upper()
    if len(limpio) < 2:
        return ""
    return limpio[:-1].lstrip("0") + "-" + limpio[-1]


# --------------------------------------------------------------------------- hilos

def propagar_contexto_en_hilos():
    """Hace que los hilos creados con threading.Thread hereden la empresa de la petición.
    (Python 3.12 y anteriores no copian el contexto solos.) Se llama una sola vez al arrancar."""
    if getattr(threading.Thread, "_directa_ctx", False):
        return
    original = threading.Thread

    class HiloConContexto(original):
        _directa_ctx = True

        # Se llama a `original` y no a super(): threading.Timer (y otras clases de librerías, como el
        # Timer que usa matplotlib al armar su caché de fuentes) heredan del Thread original pero llaman
        # a threading.Thread.__init__(self), que ahora es esta clase. Con super() eso lanzaba TypeError
        # y el módulo de la Memoria anual no cargaba en el servidor.
        def __init__(self, *a, **k):
            original.__init__(self, *a, **k)
            self._ctx_directa = contextvars.copy_context()

        def run(self):
            self._ctx_directa.run(original.run, self)

    threading.Thread = HiloConContexto


# --------------------------------------------------------------------------- cliente

class _TablaDocumentos:
    """La tabla `documentos` limitada a la empresa de la petición y a los documentos de la cuenta que
    la hace (subido_por). Los documentos antiguos sin dueño siguen visibles para toda su empresa."""

    def __init__(self, tabla, empresa, usuario):
        self._t = tabla
        self._empresa = empresa
        self._usuario = usuario

    def _marcar(self, fila):
        if isinstance(fila, list):
            return [self._marcar(f) for f in fila]
        fila = dict(fila)
        fila["empresa_rut"] = self._empresa
        if self._usuario:
            fila.setdefault("subido_por", self._usuario)
        return fila

    def _propios(self, q):
        q = q.eq("empresa_rut", self._empresa)
        if self._usuario:
            q = q.or_(f"subido_por.eq.{self._usuario},subido_por.is.null")
        return q

    def select(self, *a, **k):
        return self._propios(self._t.select(*a, **k))

    def update(self, *a, **k):
        return self._propios(self._t.update(*a, **k))

    def delete(self, *a, **k):
        return self._propios(self._t.delete(*a, **k))

    def insert(self, fila, *a, **k):
        return self._t.insert(self._marcar(fila), *a, **k)

    def upsert(self, fila, *a, **k):
        return self._t.upsert(self._marcar(fila), *a, **k)

    def __getattr__(self, nombre):
        return getattr(self._t, nombre)


class ClienteEmpresa:
    """Envuelve el cliente de Supabase (con la clave de servicio). Todo funciona igual, salvo que
    `table("documentos")` solo ve y crea documentos de la empresa de la petición en curso.
    Fuera de una petición (arranque, tareas internas) se comporta como el cliente normal."""

    def __init__(self, real):
        self._real = real

    @property
    def real(self):
        return self._real

    def reemplazar(self, real):
        self._real = real

    def table(self, nombre):
        tabla = self._real.table(nombre)
        if nombre == "documentos":
            empresa = EMPRESA_ACTUAL.get()
            if empresa:
                return _TablaDocumentos(tabla, empresa, USUARIO_ACTUAL.get())
        return tabla

    def __getattr__(self, nombre):
        return getattr(self._real, nombre)


# --------------------------------------------------------------------------- middleware

class _Rechazo(Exception):
    def __init__(self, estado, mensaje):
        super().__init__(mensaje)
        self.estado = estado
        self.mensaje = mensaje


_RUTAS_CON_DOCUMENTO = [
    re.compile(r"^/api/(?:documentos|dashboard|diagnosticos|diagnostico|progreso|analisis-reintentar|"
               r"analisis-completos|verificar-analisis|ruta-preguntas|preparar-reunion|indicadores/sugeridos)/([^/]+)"),
    re.compile(r"^/api/dashboard-comparar/([^/]+)/([^/]+)"),
]
_CLAVES_ID = ("document_id", "documento_id", "id_a", "id_b")
_CLAVES_LISTA = ("docs", "documentos")


def _ids_de_texto(valor):
    """Ids de una lista JSON (["a", "b"]) o de un texto separado por comas ("a,b")."""
    if isinstance(valor, (list, tuple, set)):
        return [str(x).strip() for x in valor if x is not None and str(x).strip()]
    return [x.strip() for x in str(valor or "").split(",") if x.strip()]


def ids_en_ruta(path):
    ids = []
    for patron in _RUTAS_CON_DOCUMENTO:
        m = patron.match(path)
        if m:
            ids.extend(m.groups())
    return ids


def ids_en_consulta(query_string):
    if isinstance(query_string, bytes):
        query_string = query_string.decode("latin-1")
    q = parse_qs(query_string or "")
    ids = []
    for k in _CLAVES_ID:
        ids.extend(q.get(k, []))
    for k in _CLAVES_LISTA:
        for v in q.get(k, []):
            ids.extend(_ids_de_texto(v))
    return ids


def ids_en_cuerpo(tipo, datos, completo):
    """Busca ids de documentos en un cuerpo JSON, formulario o multipart (solo el inicio del cuerpo)."""
    ids = []
    tipo = (tipo or "").lower()
    try:
        if "application/json" in tipo:
            if not completo:
                return ids
            obj = json.loads(datos.decode("utf-8"))
            if isinstance(obj, dict):
                for k in _CLAVES_ID:
                    if obj.get(k):
                        ids.append(str(obj[k]))
                for k in _CLAVES_LISTA:
                    ids.extend(_ids_de_texto(obj.get(k)))
        elif "application/x-www-form-urlencoded" in tipo:
            ids.extend(ids_en_consulta(datos))
        elif "multipart/form-data" in tipo:
            texto = datos.decode("latin-1")
            for k in _CLAVES_ID + _CLAVES_LISTA:
                for m in re.finditer(r'name="%s"\r?\n\r?\n([^\r\n]*)' % re.escape(k), texto):
                    ids.extend(_ids_de_texto(m.group(1)) if k in _CLAVES_LISTA else [m.group(1).strip()])
    except Exception:
        pass
    return ids


# --------------------------------------------------------------------------- auditoría

# No se registran el sondeo del avance (cada pocos segundos) ni las imágenes de cada página del visor.
_RUTAS_SIN_AUDITORIA = re.compile(r"^/api/(?:progreso/|documentos/[^/]+/pagina/[^/]+/imagen$)")
_AGRUPAR_SEGUNDOS = 60      # el mismo acceso repetido dentro de este plazo se guarda una sola vez
_MAX_DOCUMENTOS_POR_PETICION = 10


def accion_de(metodo, path):
    """Tipo de acción sobre el documento, según la ruta (para leer el registro sin conocer la API)."""
    if path.startswith("/api/auditoria"):
        return "ver_auditoria"
    if metodo == "DELETE":
        return "eliminar"
    if path.startswith("/api/subir-informe"):
        return "subir"
    if path.endswith(("/pdf", "/excel", "/original")) or path.startswith("/api/informe"):
        return "descargar"
    if path.startswith(("/api/consultar", "/api/verificar/", "/api/ruta-preguntas")) or path.endswith("/respuestas"):
        return "consultar"
    if path.startswith(("/api/analisis-reintentar", "/api/verificar-analisis/")):
        return "analizar"
    if metodo == "GET":
        return "ver"
    return "modificar"


def resultado_de(codigo):
    if codigo is None or codigo >= 500:
        return "error"
    if codigo < 400:
        return "permitido"
    if codigo in (401, 403, 404):
        return "denegado"
    return "error"


class RegistroAuditoria:
    """Guarda quién accedió a qué documento, cuándo y con qué resultado (tabla auditoria_accesos,
    migracion_v11). No guarda tokens, contraseñas, preguntas ni contenido de documentos.
    Escribe en segundo plano para no demorar las respuestas. Si la tabla no existe, se apaga 10 minutos
    y la app sigue funcionando."""

    TABLA = "auditoria_accesos"

    def __init__(self, obtener_cliente, en_segundo_plano=True, ahora=time.time):
        self._cliente = obtener_cliente
        self._en_segundo_plano = en_segundo_plano
        self._ahora = ahora
        self._cola = queue.Queue(maxsize=5000)
        self._recientes = {}
        self._apagado_hasta = 0.0
        self._hilo = None
        self._cerrojo = threading.Lock()

    def registrar(self, usuario_id, empresa, ids, metodo, path, codigo):
        if not ids or _RUTAS_SIN_AUDITORIA.match(path) or self._ahora() < self._apagado_hasta:
            return
        accion, resultado, t = accion_de(metodo, path), resultado_de(codigo), self._ahora()
        filas = []
        for doc in list(dict.fromkeys(str(i)[:200] for i in ids if i))[:_MAX_DOCUMENTOS_POR_PETICION]:
            clave = (usuario_id, empresa, doc, accion, resultado, path)
            with self._cerrojo:
                if self._recientes.get(clave, 0) > t:
                    continue
                if len(self._recientes) > 5000:
                    self._recientes.clear()
                self._recientes[clave] = t + _AGRUPAR_SEGUNDOS
            filas.append({
                "accedido_en": datetime.now(timezone.utc).isoformat(),
                "usuario_id": usuario_id, "empresa_rut": empresa, "document_id": doc,
                "accion": accion, "metodo": metodo, "ruta": path[:300],
                "resultado": resultado, "codigo_http": codigo,
            })
        if not filas:
            return
        if not self._en_segundo_plano:
            self._guardar(filas)
            return
        for f in filas:
            try:
                self._cola.put_nowait(f)
            except queue.Full:
                print("[AUDITORIA] Cola llena; se descarta un registro.", flush=True)
        self._asegurar_hilo()

    def _asegurar_hilo(self):
        with self._cerrojo:
            if self._hilo is None or not self._hilo.is_alive():
                self._hilo = threading.Thread(target=self._trabajar, name="auditoria", daemon=True)
                self._hilo.start()

    def _trabajar(self):
        while True:
            lote = [self._cola.get()]
            while len(lote) < 50:
                try:
                    lote.append(self._cola.get_nowait())
                except queue.Empty:
                    break
            self._guardar(lote)

    def _guardar(self, filas):
        if self._ahora() < self._apagado_hasta:
            return
        try:
            self._cliente().table(self.TABLA).insert(filas).execute()
        except Exception as e:  # noqa: BLE001 - la auditoría nunca bota una petición
            self._apagado_hasta = self._ahora() + 600
            print(f"[AUDITORIA] No se pudo guardar ({str(e)[:160]}); ¿falta correr migracion_v11_auditoria.sql? "
                  "Se reintenta en 10 minutos.", flush=True)


class AutenticacionDirecta:
    """Middleware ASGI. `obtener_cliente()` debe devolver el cliente REAL de Supabase (clave de servicio).
    `auditoria`: dónde registrar los accesos a documentos (por defecto, la tabla auditoria_accesos;
    AUDITORIA_ACCESOS=0 lo desactiva)."""

    def __init__(self, app, obtener_cliente, auditoria=None):
        self.app = app
        self._cliente = obtener_cliente
        self._sesiones = {}
        self._empresas = {}
        self._propios = {}
        self._cerrojo = threading.Lock()
        if auditoria is None and os.getenv("AUDITORIA_ACCESOS", "1").strip().lower() not in ("0", "false", "no"):
            auditoria = RegistroAuditoria(obtener_cliente)
        self._auditoria = auditoria

    def _auditar(self, usuario_id, empresa, ids, metodo, path, codigo):
        if not self._auditoria or not ids:
            return
        try:
            self._auditoria.registrar(usuario_id, empresa, ids, metodo, path, codigo)
        except Exception as e:  # noqa: BLE001
            print(f"[AUDITORIA] {e}", flush=True)

    # ---- consultas (corren en un hilo) ----
    def _empresa_activa(self, rut):
        ahora = time.time()
        hit = self._empresas.get(rut)
        if hit and hit > ahora:
            return True
        try:
            filas = (self._cliente().table("empresas_autorizadas").select("rut")
                     .eq("rut", rut).eq("activa", True).limit(1).execute().data or [])
        except Exception as e:  # noqa: BLE001
            print(f"[SEGURIDAD] No se pudo leer empresas_autorizadas: {e}", flush=True)
            raise _Rechazo(503, "No se pudo verificar tu empresa. Revisa la configuración del servidor.")
        if not filas:
            return False
        self._empresas[rut] = ahora + _VIGENCIA_EMPRESA
        return True

    def _validar(self, token):
        clave = hashlib.sha256(token.encode()).hexdigest()
        ahora = time.time()
        hit = self._sesiones.get(clave)
        if hit and hit[0] > ahora:
            return hit[1]
        try:
            usuario = self._cliente().auth.get_user(token).user
        except Exception:  # noqa: BLE001
            usuario = None
        if usuario is None:
            raise _Rechazo(401, "Tu sesión venció o no es válida. Vuelve a iniciar sesión.")
        if not getattr(usuario, "email_confirmed_at", None):
            raise _Rechazo(403, "Confirma tu correo antes de usar DIRECTA.")
        meta = getattr(usuario, "app_metadata", None) or {}
        empresa = rut_normal(meta.get("rut_empresa"))
        if not empresa or not self._empresa_activa(empresa):
            raise _Rechazo(403, "Tu cuenta no tiene una empresa habilitada en DIRECTA.")
        datos = (str(usuario.id), empresa)
        with self._cerrojo:
            if len(self._sesiones) > 2000:
                self._sesiones.clear()
            self._sesiones[clave] = (ahora + _VIGENCIA_SESION, datos)
        return datos

    def _verificar_documentos(self, ids, empresa, usuario=None):
        ahora = time.time()
        pendientes = sorted({i for i in ids if i and not i.startswith("__")
                             and self._propios.get((empresa, usuario, i), 0) <= ahora})
        if not pendientes:
            return
        try:
            filas = (self._cliente().table("documentos").select("id, empresa_rut, subido_por")
                     .in_("id", pendientes).execute().data or [])
        except Exception as e:  # noqa: BLE001
            print(f"[SEGURIDAD] No se pudo comprobar el dueño del documento: {e}", flush=True)
            raise _Rechazo(503, "No se pudo verificar el documento. Inténtalo de nuevo.")
        for f in filas:
            if rut_normal(f.get("empresa_rut")) != empresa:
                raise _Rechazo(404, "Documento no encontrado.")
            dueno = f.get("subido_por")
            if dueno and usuario and str(dueno) != str(usuario):
                raise _Rechazo(404, "Documento no encontrado.")  # es de otra cuenta de la misma empresa
            self._propios[(empresa, usuario, f["id"])] = ahora + _VIGENCIA_PROPIEDAD
        if len(self._propios) > 5000:
            self._propios.clear()

    # ---- ASGI ----
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        metodo = scope["method"]
        if metodo == "OPTIONS" or not path.startswith("/api/"):
            return await self.app(scope, receive, send)

        cabeceras = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        auth = cabeceras.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        recibir = receive
        # Documentos que se piden (ruta y consulta); se conocen antes de validar, para registrar también
        # los intentos sin sesión.
        ids = ids_en_ruta(path) + ids_en_consulta(scope.get("query_string", b""))
        usuario_id = empresa = None
        try:
            if not token:
                raise _Rechazo(401, "Inicia sesión para usar DIRECTA.")
            usuario_id, empresa = await run_in_threadpool(self._validar, token)

            if metodo in ("POST", "PUT", "PATCH", "DELETE"):
                mensajes, completo, total = [], False, 0
                while True:
                    m = await receive()
                    mensajes.append(m)
                    if m["type"] != "http.request":
                        break
                    total += len(m.get("body", b""))
                    if not m.get("more_body", False):
                        completo = True
                        break
                    if total >= _BYTES_A_REVISAR:
                        break
                ids += ids_en_cuerpo(cabeceras.get("content-type"), b"".join(
                    m.get("body", b"") for m in mensajes if m["type"] == "http.request"), completo)

                async def recibir():  # noqa: F811 - reenvía lo ya leído y sigue con el resto
                    if mensajes:
                        return mensajes.pop(0)
                    return await receive()

            if ids:
                await run_in_threadpool(self._verificar_documentos, ids, empresa, usuario_id)
        except _Rechazo as r:
            self._auditar(usuario_id, empresa, ids, metodo, path, r.estado)
            respuesta = JSONResponse({"ok": False, "error": r.mensaje}, status_code=r.estado)
            return await respuesta(scope, receive, send)

        enviar = send
        codigo = []
        if ids and self._auditoria:
            async def enviar(m):  # noqa: F811 - registra el acceso con el código de la respuesta
                if m["type"] == "http.response.start" and not codigo:
                    codigo.append(m["status"])
                    self._auditar(usuario_id, empresa, ids, metodo, path, m["status"])
                await send(m)

        scope.setdefault("state", {})
        scope["state"]["empresa_rut"] = empresa
        scope["state"]["usuario_id"] = usuario_id
        t1 = EMPRESA_ACTUAL.set(empresa)
        t2 = USUARIO_ACTUAL.set(usuario_id)
        try:
            await self.app(scope, recibir, enviar)
        except Exception:
            if not codigo:
                self._auditar(usuario_id, empresa, ids, metodo, path, 500)
            raise
        finally:
            EMPRESA_ACTUAL.reset(t1)
            USUARIO_ACTUAL.reset(t2)
