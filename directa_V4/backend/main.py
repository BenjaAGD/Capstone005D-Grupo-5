import os
import re
import io
import time
import json
import uuid
import shutil
import threading
import traceback
import unicodedata
from functools import lru_cache
from datetime import datetime

from dotenv import load_dotenv

from fastapi import FastAPI, UploadFile, File, Form, Body
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from supabase import create_client, Client

from langchain_community.document_loaders import PyPDFLoader
from langchain_text_splitters import RecursiveCharacterTextSplitter

import docx
import openpyxl

from xhtml2pdf import pisa

from ia_config import (
    generar_embeddings_batch,
    generar_embedding_pregunta,
    llamar_llm_chat,
    llamar_llm_analisis,
    parsear_json_respuesta,
    TAMANO_LOTE_EMBEDDING,
    PAUSA_ENTRE_LOTES,
)

from agentes import obtener_agente, listar_agentes, listar_agentes_soporte
import agentes as _agentes_mod
import ia_config as _ia_mod
import verificador
import extraccion
from starlette.concurrency import run_in_threadpool


load_dotenv()

import seguridad
import registro

SUPABASE_URL = os.getenv("SUPABASE_URL")
# Clave de servicio: solo vive en el servidor (Render). Con ella el backend lee las tablas cerradas por
# migracion_v8. Si falta, se usa SUPABASE_KEY (anon) y el servidor avisa: sin la clave de servicio no puede
# validar sesiones ni leer empresas_autorizadas.
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY") or os.getenv("SUPABASE_KEY")

if not SUPABASE_URL: raise Exception("Falta SUPABASE_URL")
if not SUPABASE_KEY: raise Exception("Falta SUPABASE_SERVICE_ROLE_KEY")
if not os.getenv("SUPABASE_SERVICE_ROLE_KEY"):
    print("[SEGURIDAD] Falta SUPABASE_SERVICE_ROLE_KEY: se usa SUPABASE_KEY. "
          "Las rutas /api/ no podrán validar sesiones hasta que la configures.", flush=True)

seguridad.propagar_contexto_en_hilos()
# `supabase` filtra la tabla documentos por la empresa de la petición (ver seguridad.py).
supabase = seguridad.ClienteEmpresa(create_client(SUPABASE_URL, SUPABASE_KEY))


def _es_error_conexion(e):
    t = (type(e).__name__ + " " + str(e)).lower()
    return any(x in t for x in ("disconnected", "remoteprotocol", "connectionterminated", "readerror",
                                "connecterror", "reset by peer", "timed out", "timeout", "closed"))


def _reconectar_supabase():
    """Crea un cliente nuevo. Todo el código usa la variable global `supabase`, así que toma el nuevo solo."""
    try:
        supabase.reemplazar(create_client(SUPABASE_URL, SUPABASE_KEY))
    except Exception as e:
        print(f"[DB] No se pudo reconectar: {e}", flush=True)


def _reintentar_db(fn, intentos=3):
    import functools

    @functools.wraps(fn)
    def envoltura(*a, **k):
        for n in range(1, intentos + 1):
            try:
                return fn(*a, **k)
            except Exception as e:
                if n == intentos or not _es_error_conexion(e):
                    raise
                print(f"[DB] Conexión perdida ({e}); reintentando {n}/{intentos - 1}", flush=True)
                time.sleep(0.6 * n)
                _reconectar_supabase()
    return envoltura

app = FastAPI(title="Directa MVP", version="3.0")

# Sesión obligatoria en /api/*. Se agrega ANTES que CORS para que CORS quede por fuera
# y los errores 401/403 también lleguen con sus cabeceras CORS.
app.add_middleware(seguridad.AutenticacionDirecta, obtener_cliente=lambda: supabase.real)

# CORS: solo lo necesitan las páginas web que llaman directo al backend desde otro dominio. La app de
# Android no envía "Origin" y la versión web de Docker llega por nginx en el mismo dominio (/api).
# - CORS_ORIGINS: dominios web permitidos, separados por coma (ej. https://directa.midominio.cl).
# - CORS_PERMITIR_LOCALHOST=1 (por defecto): permite http://localhost:<puerto> y 127.0.0.1, que usa
#   `flutter run -d chrome` en desarrollo. Ponlo en 0 si no se desarrolla contra este servidor.
# La sesión viaja en el encabezado Authorization (no en cookies), así que no se permiten credenciales.
CORS_ORIGINS = [o.strip().rstrip("/") for o in (os.getenv("CORS_ORIGINS") or "").split(",") if o.strip()]
CORS_PERMITIR_LOCALHOST = os.getenv("CORS_PERMITIR_LOCALHOST", "1").strip().lower() not in ("0", "false", "no")
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$" if CORS_PERMITIR_LOCALHOST else None,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
    expose_headers=["X-Request-ID"],
    max_age=600,
)

# Id por petición (cabecera X-Request-ID) y registro de errores 5xx sin datos sensibles (registro.py).
# Va por fuera de todo, para que también las respuestas 401/403 y los errores lleven el id.
app.add_middleware(registro.IdentificadorPeticion)

for _mod in ("dashboard", "memoria", "indicadores", "guia", "tono", "memoria_pdf", "lectura"):
    try:
        _m = __import__(_mod)
        app.include_router(_m.crear_router(lambda: supabase))
    except Exception as _e:
        print(f"[aviso] módulo '{_mod}' no cargado: {_e}")

try:  # Frente C2: valoraciones y lecciones (la prueba de una lección usa el mismo chat de la app)
    import aprendizaje as _aprendizaje
    app.include_router(_aprendizaje.crear_router(lambda: supabase, responder=lambda *a: _responder_para_prueba(*a)))
except Exception as _e:
    print(f"[aviso] módulo 'aprendizaje' no cargado: {_e}")

# Páginas web del MVP: los HTML están en web/ y sus estilos y scripts en web/css y web/js.
# Las páginas los piden con rutas relativas (css/..., js/...), por eso se publican en /css y /js.
_WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
for _carpeta in ("css", "js"):
    if os.path.isdir(os.path.join(_WEB, _carpeta)):
        app.mount(f"/{_carpeta}", StaticFiles(directory=os.path.join(_WEB, _carpeta)), name=_carpeta)

progreso_documentos = {}
diagnosticos_en_memoria = {}
jobs_analisis = {}

CHUNKS_POR_AGENTE = 12


def _entero_env(nombre, defecto):
    v = (os.getenv(nombre) or "").strip()
    return int(v) if v else defecto


# Cuánto del documento ve cada grupo de agentes y cuánto puede responder, SEGÚN EL PROVEEDOR.
# Con Groq (plan gratis, pocos tokens por minuto) el documento se recortaba a 9.000 caracteres por
# grupo: 2 o 3 páginas de una memoria de 150. Gemini admite ~1M de tokens de contexto, así que cada
# grupo recibe todo lo relevante y, si no cabe, el documento se analiza por partes (ver
# _analizar_grupo). Todo se puede ajustar por variable de entorno.
_CONTEXTO_GRANDE = _ia_mod.AI_PROVIDER == "gemini"
CHUNKS_POR_GRUPO = _entero_env("CHUNKS_POR_GRUPO", 5000 if _CONTEXTO_GRANDE else 30)
CHARS_POR_CHUNK = 4000           # solo para estimar costo; los fragmentos entran completos al prompt

REINTENTAR_ANALISIS = os.getenv("REINTENTAR_ANALISIS", "1").strip().lower() not in ("0", "false", "no")
CONTEXTO_MAX_CHARS = _entero_env("CONTEXTO_MAX_CHARS", 240000 if _CONTEXTO_GRANDE else 9000)
CONTEXTO_MAX_CHARS_INTEGRADORES = _entero_env("CONTEXTO_MAX_CHARS_INTEGRADORES", 160000 if _CONTEXTO_GRANDE else 6000)
MAX_TOKENS_GRUPO = _entero_env("MAX_TOKENS_GRUPO", 24000 if _CONTEXTO_GRANDE else 4500)
MAX_TOKENS_INTEGRADORES = _entero_env("MAX_TOKENS_INTEGRADORES", 16000 if _CONTEXTO_GRANDE else 3500)
MAX_TOKENS_CHAT = _entero_env("MAX_TOKENS_CHAT", 3000 if _CONTEXTO_GRANDE else 1500)
# Si lo relevante no cabe en un solo llamado: hasta N partes con solapamiento, que luego se combinan.
ANALISIS_MAX_PARTES = _entero_env("ANALISIS_MAX_PARTES", 6 if _CONTEXTO_GRANDE else 1)
ANALISIS_SOLAPE_FRAGMENTOS = _entero_env("ANALISIS_SOLAPE_FRAGMENTOS", 2)
RESUMEN_PREVIO_CHARS = 1200 if _CONTEXTO_GRANDE else 400
# Chat y verificador: una tabla partida en la búsqueda se reemplaza por la tabla completa si mide
# hasta esto (migracion_v10). Más larga, se dejan solo los trozos encontrados.
MAX_CHARS_TABLA_COMPLETA = _entero_env("MAX_CHARS_TABLA_COMPLETA", 12000 if _CONTEXTO_GRANDE else 4000)

SCORE_DESDE_SENALES = os.getenv("SCORE_DESDE_SENALES", "1") != "0"
PENALIZACION_SEVERIDAD = {"crítica": 30, "alta": 15, "media": 6, "baja": 2}
SCORE_SIN_SENALES = 90
SCORE_MINIMO = 5

PAUSA_ENTRE_GRUPOS = 3
SEGUNDOS_POR_GRUPO = 60
SEGUNDOS_POR_CHUNK_EMBEDDING = 0.6


GRUPOS_ANALISIS = [
    {"nombre": "Ola 1 · Financiero + Ciberseguridad",
     "agentes": ["financiero", "ciberseguridad"], "recibe_resumenes": False},
    {"nombre": "Ola 2 · Auditoría + Legal + Capital + Operaciones",
     "agentes": ["auditoria", "legal", "capital", "operaciones"], "recibe_resumenes": True},
    {"nombre": "Ola 3 · Comercial + RRHH + Tecnología + Compensación",
     "agentes": ["comercial", "rrhh", "tecnologia", "compensacion"], "recibe_resumenes": True},
    {"nombre": "Ola 4 · ESG + Stakeholders",
     "agentes": ["esg", "stakeholders"], "recibe_resumenes": True},
    {"nombre": "Ola 5 · Integradores: Riesgos + Estrategia",
     "agentes": ["riesgos", "estrategia"], "recibe_resumenes": True,
     "resumen_extendido": True,
     "contexto_chars": CONTEXTO_MAX_CHARS_INTEGRADORES,
     "max_tokens": MAX_TOKENS_INTEGRADORES},
]

TODOS_LOS_AGENTES = [
    "financiero", "ciberseguridad", "auditoria", "legal",
    "capital", "operaciones", "comercial", "rrhh",
    "tecnologia", "compensacion", "esg", "stakeholders",
    "riesgos", "estrategia",
]

KEYWORDS_AGENTE = {
    "financiero": ["ingreso", "ebitda", "margen", "utilidad", "balance", "flujo", "efectivo", "caja", "deuda",
                   "patrimonio", "resultado", "ventas", "costo", "gasto", "presupuesto", "liquidez", "covenant",
                   "apalancamiento", "capital de trabajo", "tipo de cambio", "estado de resultados", "proyeccion",
                   "resultado atribuible", "pérdida del ejercicio", "ganancia bruta", "análisis razonado"],
    "riesgos": ["riesgo", "exposición", "mitigación", "matriz", "contingencia", "amenaza", "impacto",
                "probabilidad", "control", "apetito", "gestión de riesgos", "independiente", "escenario",
                "sensibilidad", "concentración"],
    "ciberseguridad": ["ciberseguridad", "ciber", "seguridad", "incidente", "vulnerabilidad", "pentest", "iso",
                       "nist", "acceso", "firewall", "phishing", "ransomware", "parche", "mfa", "autenticación",
                       "respaldo", "cve", "soc", "controles"],
    "auditoria": ["auditoría", "auditor", "control interno", "hallazgo", "provisión", "material", "revisión",
                  "observación", "deficiencia", "conciliación", "reversión", "carta de control", "salvedad",
                  "recurrente", "estados financieros", "opinión"],
    "legal": ["legal", "litigio", "juicio", "contrato", "regulatorio", "cumplimiento", "multa", "sanción",
              "abogado", "demanda", "contingencia", "probable", "dispensa", "covenant", "tribunal", "laboral",
              "cmf", "superintendencia", "patrimonio mínimo", "filial"],
    "capital": ["capex", "inversión", "roic", "retorno", "proyecto", "tir", "van", "payback", "activo fijo",
                "expansión", "ampliación", "wacc", "costo de capital", "sobrecosto", "desviación", "avance físico"],
    "operaciones": ["operación", "operativo", "planta", "producción", "suministro", "proveedor", "logística",
                    "inventario", "continuidad", "capacidad", "oee", "cobertura", "contrato exclusivo", "spot",
                    "stock", "bodega", "mantención", "paro", "simulacro", "abastecimiento"],
    "comercial": ["venta", "cliente", "pipeline", "comercial", "mercado", "precio", "pricing", "cuota",
                  "segmento", "canal", "competencia", "concentración", "tasa de cierre", "cartera",
                  "participación de mercado", "churn"],
    "rrhh": ["personal", "empleado", "dotación", "rotación", "clima", "talento", "sucesión", "sucesor",
             "capacitación", "remuneración", "sindicato", "rrhh", "recursos humanos", "ausentismo",
             "negociación colectiva", "cargo clave", "colaboradores", "huelga"],
    "tecnologia": ["tecnología", "sistema", "software", "infraestructura", "ti", "digital", "proyecto ti",
                   "obsolescencia", "proveedor ti", "plataforma", "erp", "crm", "servidor", "migración",
                   "soporte del fabricante", "nube", "licencia", "implementación", "go-live"],
    "compensacion": ["compensación", "incentivo", "bono", "sueldo", "benchmark", "meta ejecutiva",
                     "remuneración variable", "percentil", "política de compensación", "clawback",
                     "plan de incentivos", "remuneración", "gerencia"],
    "esg": ["esg", "sostenibilidad", "emisión", "carbono", "ambiental", "climático", "ncg 461", "social",
            "gobernanza", "huella", "alcance 1", "alcance 2", "alcance 3", "estrés hídrico", "transición",
            "descarbonización", "tcfd", "diversidad", "residuos", "energía"],
    "stakeholders": ["stakeholder", "grupos de interés", "reputación", "comunidad", "regulador", "prensa",
                     "accionista", "relacionamiento", "medio", "huelga", "sindicato", "carta", "conflicto",
                     "vecinos", "mitigación", "negociación colectiva"],
    "estrategia": ["estrategia", "estratégico", "plan", "visión", "misión", "objetivo", "meta", "kpi", "rumbo",
                   "transformación", "pilar", "avance", "hoja de ruta", "iniciativa", "horizonte"],
    "general": [],
}


def guardar_documento(document_id, nombre_archivo, total_paginas):
    # `supabase` ya limita `documentos` a la empresa de la petición y marca el documento nuevo con ella.
    existe = supabase.table("documentos").select("id").eq("id", document_id).execute()
    if len(existe.data) == 0:
        supabase.table("documentos").insert({
            "id": document_id,
            "titulo": nombre_archivo,
            "nombre_archivo": nombre_archivo,
            "total_paginas": total_paginas,
            "estado": "Procesando",
        }).execute()


def actualizar_estado(document_id, estado):
    try:
        supabase.table("documentos").update({"estado": estado}).eq("id", document_id).execute()
    except Exception as e:
        print(f"[ESTADO] No se pudo actualizar: {e}", flush=True)


def _contar_chunks_doc(document_id):
    try:
        r = supabase.table("document_chunks").select("id", count="exact").eq("document_id", document_id).limit(1).execute()
        return r.count or 0
    except Exception:
        return None


_CHUNKS_CON_ORDEN = True  # se apaga solo si la columna `orden` no existe (ver base_de_datos.sql)


def guardar_chunks_batch(document_id, items):
    global _CHUNKS_CON_ORDEN
    if not items:
        return
    payload = []
    for it in items:
        fila = {"document_id": document_id, "content": it["content"], "page_number": it["page_number"],
                "entity": None, "embedding": it["embedding"]}
        if _CHUNKS_CON_ORDEN and it.get("orden") is not None:
            fila["orden"] = it["orden"]
        payload.append(fila)
    n0 = _contar_chunks_doc(document_id)
    for intento in (1, 2, 3):
        try:
            supabase.table("document_chunks").insert(payload).execute()
            return
        except Exception as e:
            if _CHUNKS_CON_ORDEN and "orden" in str(e).lower() and any("orden" in f for f in payload):
                # La columna no existe todavía: se guarda sin ella y no se vuelve a intentar con ella.
                _CHUNKS_CON_ORDEN = False
                print("[DB] Columna 'orden' ausente en document_chunks; se guarda sin orden.", flush=True)
                payload = [{k: v for k, v in f.items() if k != "orden"} for f in payload]
                continue
            if intento == 3 or not _es_error_conexion(e):
                raise
            print(f"[DB] Conexión perdida guardando lote ({e}); reintentando {intento}/2", flush=True)
            time.sleep(0.8 * intento)
            _reconectar_supabase()
            n1 = _contar_chunks_doc(document_id)
            if n0 is not None and n1 is not None and n1 >= n0 + len(payload):
                return  # el lote sí se había guardado: no se repite


# Tablas completas y búsqueda por palabras (migracion_v10). Si la migración no está aplicada, la
# función se apaga 10 minutos y todo sigue como antes (solo búsqueda por significado).
_V10_APAGADO_HASTA = {"tablas": 0.0, "texto": 0.0}


def _v10_activo(que):
    return time.time() >= _V10_APAGADO_HASTA[que]


def _v10_apagar(que, error):
    if _v10_activo(que):
        print(f"[V10] {que} no disponible ({str(error)[:160]}); ¿falta correr migracion_v10_tablas_y_busqueda.sql?",
              flush=True)
    _V10_APAGADO_HASTA[que] = time.time() + 600


def guardar_tablas_documento(document_id, bloques):
    """Guarda cada tabla del documento completa, con su página. Devuelve cuántas guardó."""
    filas = []
    for texto, pagina in bloques:
        for t in extraccion.tablas_de_texto(texto or ""):
            filas.append({"document_id": document_id, "page_number": pagina, "orden": len(filas),
                          "titulo": t["titulo"][:300], "encabezado": t["encabezado"], "filas": t["filas"],
                          "markdown": t["markdown"]})
    if not filas or not _v10_activo("tablas"):
        return 0
    try:
        # Si el mismo documento se vuelve a subir, sus tablas anteriores no se duplican.
        supabase.table("document_tablas").delete().eq("document_id", document_id).execute()
        for i in range(0, len(filas), 100):
            supabase.table("document_tablas").insert(filas[i:i + 100]).execute()
        print(f"[TABLAS] {len(filas)} tablas completas guardadas", flush=True)
        return len(filas)
    except Exception as e:  # noqa: BLE001 - sin la tabla, el documento se procesa igual
        _v10_apagar("tablas", e)
        return 0


def completar_tablas(document_id, chunks, max_chars=None):
    """Si un fragmento es un trozo de una tabla, lo reemplaza por la tabla completa (con su título y
    encabezado), una sola vez por tabla. Las tablas más largas que `max_chars` quedan como estaban."""
    max_chars = max_chars or MAX_CHARS_TABLA_COMPLETA
    candidatos = [c for c in chunks if extraccion.es_fragmento_de_tabla(c.get("content"))]
    paginas = sorted({c.get("page_number") for c in candidatos if c.get("page_number") is not None})
    if not paginas or not _v10_activo("tablas"):
        return chunks
    try:
        resp = (supabase.table("document_tablas").select("id, page_number, titulo, markdown")
                .eq("document_id", document_id).in_("page_number", paginas).limit(300).execute())
        tablas = resp.data or []
    except Exception as e:  # noqa: BLE001
        _v10_apagar("tablas", e)
        return chunks
    if not tablas:
        return chunks
    salida, usadas = [], set()
    for c in chunks:
        contenido = c.get("content") or ""
        if not extraccion.es_fragmento_de_tabla(contenido):
            salida.append(c)
            continue
        t = extraccion.tabla_de_fragmento(contenido, [x for x in tablas if x.get("page_number") == c.get("page_number")])
        if not t:
            salida.append(c)
            continue
        if t["id"] in usadas:
            continue  # otro trozo de esta tabla ya va completo
        completa = t.get("markdown") or ""
        if len(completa) > max_chars or len(completa) <= len(contenido):
            salida.append(c)
            continue
        usadas.add(t["id"])
        salida.append({**c, "content": completa, "tabla_completa": True})
    return salida


def _obtener_analisis_guardado(document_id, agente_key):
    try:
        resp = (supabase.table("analisis").select("resultado")
                .eq("document_id", document_id).eq("agente", agente_key).limit(1).execute())
        if resp.data:
            return resp.data[0]["resultado"]
    except Exception as e:
        print(f"[CACHE] Error leyendo {agente_key}: {e}", flush=True)
    return None


def _guardar_analisis(document_id, agente_key, resultado):
    for intento in (1, 2, 3):
        try:
            supabase.table("analisis").delete().eq("document_id", document_id).eq("agente", agente_key).execute()
            supabase.table("analisis").insert({
                "document_id": document_id, "agente": agente_key,
                "resultado": resultado, "score": resultado.get("score", 0),
            }).execute()
            return
        except Exception as e:
            if intento < 3 and _es_error_conexion(e):
                print(f"[DB] Conexión perdida guardando {agente_key}; reintentando", flush=True)
                time.sleep(0.8 * intento)
                _reconectar_supabase()
                continue
            print(f"[CACHE] No se pudo guardar {agente_key}: {e}", flush=True)
            return


def _obtener_todos_los_analisis(document_id):
    for intento in (1, 2, 3):
        try:
            resp = (supabase.table("analisis").select("agente, resultado")
                    .eq("document_id", document_id).execute())
            return {row["agente"]: row["resultado"] for row in (resp.data or [])}
        except Exception as e:
            if intento < 3 and _es_error_conexion(e):
                print(f"[DB] Conexión perdida leyendo análisis; reintentando", flush=True)
                time.sleep(0.8 * intento)
                _reconectar_supabase()
                continue
            print(f"[CACHE] Error leyendo análisis: {e}", flush=True)
            return {}


def _normalizar_layout(texto):
    """El modo 'layout' de pypdf mantiene las tablas alineadas en columnas con muchos espacios.
    Se convierten esas separaciones en ' | ' para que cada fila quede como
    'Acero galvanizado | 78% | 1 contrato exclusivo + spot | 22 | 30' y el modelo no confunda
    qué número va con qué encabezado (el modo normal deja cada celda en una línea suelta)."""
    lineas = []
    for linea in (texto or "").splitlines():
        linea = re.sub(r"[ \t]{3,}", " | ", linea.strip())
        linea = re.sub(r"[ \t]{2,}", " ", linea)
        lineas.append(linea)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lineas)).strip()


_CELDA_NUM = re.compile(r"^[(\-\u2013+]?\$?\d[\d.,]*\)?%?$|^[-\u2013\u2014]$")


def _filas_tabla(texto_layout):
    """Del texto en modo 'layout' toma SOLO las filas que parecen de una tabla (una etiqueta y
    2 o más cifras en columnas) y las deja como 'Etiqueta | 2,5 | 8,1 | (5,5)', con la fila de
    encabezados que las precede. La prosa NO se toma de aquí: en el modo layout los textos
    justificados salen con letras separadas y las memorias de dos o tres columnas se mezclan
    renglón a renglón (para la prosa se usa el modo normal)."""
    filas, previa, en_bloque = [], None, False
    for linea in (texto_layout or "").splitlines():
        partes = [x.strip() for x in re.split(r"[ \t]{3,}", linea.strip()) if x.strip()]
        nums = sum(1 for x in partes[1:] if _CELDA_NUM.match(x))
        es_fila = (3 <= len(partes) <= 12 and not _CELDA_NUM.match(partes[0])
                   and re.search(r"[A-Za-zÁÉÍÓÚÑáéíóúñ]{2}", partes[0]) is not None
                   and nums >= 2 and nums * 2 >= len(partes) - 1
                   and all(len(x) <= 40 for x in partes[1:] if not _CELDA_NUM.match(x)))
        if es_fila:
            if not en_bloque and previa and len(previa) >= 2:
                filas.append(" | ".join(previa))
            filas.append(" | ".join(partes))
            en_bloque = True
        else:
            en_bloque = False
        previa = partes if len(partes) >= 2 else None
    return "\n".join(filas)


def _quitar_encabezados_repetidos(paginas):
    """Quita los encabezados y pies que se repiten en muchas páginas ('Compañía X S.A.', 'Análisis
    Razonado', 'Memoria Anual 2017'…). Gastaban un 5-10% del texto que ve cada agente. Solo se
    eliminan líneas de 12+ letras que aparecen en al menos el 20% de las páginas (mínimo 8)."""
    if len(paginas) < 12:
        return paginas

    def clave(linea):
        return re.sub(r"\d+", "#", " ".join(linea.split())).strip().lower()

    conteo = {}
    for texto, _ in paginas:
        for k in {clave(l) for l in texto.splitlines() if 12 <= len(l.strip()) <= 120 and len(re.findall(r"\d+", l)) <= 3}:
            conteo[k] = conteo.get(k, 0) + 1
    minimo = max(8, int(len(paginas) * 0.20))
    repetidas = {k for k, n in conteo.items()
                 if n >= minimo and sum(c.isalpha() for c in k) >= 12 and not k.startswith("[tabla")}
    if not repetidas:
        return paginas
    limpias = []
    for texto, nro in paginas:
        # Las filas de tablas ("| ... |") y sus títulos nunca se quitan aunque se repitan
        # (los encabezados de los estados financieros se repiten en muchas páginas).
        lineas = [l for l in texto.splitlines()
                  if l.lstrip().startswith(("|", "Tabla:", "[Hoja")) or not (12 <= len(l.strip()) <= 120 and len(re.findall(r"\d+", l)) <= 3 and clave(l) in repetidas)]
        limpias.append((re.sub(r"\n{3,}", "\n\n", "\n".join(lineas)).strip(), nro))
    return limpias


def _cargar_pdf(ruta):
    """Carga el PDF. El texto de la página sale del modo normal (respeta las columnas y no
    rompe las palabras). Si la página trae tablas, se agrega debajo un bloque con sus filas
    alineadas con ' | ' (modo layout) para que el modelo no confunda qué cifra va con qué
    encabezado. Si el modo layout no está disponible o falla, queda solo el texto normal."""
    paginas = PyPDFLoader(ruta).load()
    base = [(p.page_content or "", int(p.metadata.get("page", 0)) + 1) for p in paginas]
    try:
        lay = PyPDFLoader(ruta, extraction_mode="layout").load()
    except TypeError:
        print("[PDF] extraction_mode='layout' no disponible; solo texto normal", flush=True)
        return base
    except Exception as e:
        print(f"[PDF] Modo layout falló ({e}); solo texto normal", flush=True)
        return base
    por_pagina = {}
    for p in lay:
        try:
            tabla = _filas_tabla(p.page_content)
        except Exception:
            tabla = ""
        if tabla:
            por_pagina[int(p.metadata.get("page", 0)) + 1] = tabla
    salida = []
    for texto, nro in base:
        if nro in por_pagina:
            md = extraccion.filas_heuristicas_a_markdown(por_pagina[nro], f"Tabla de la página {nro}")
            if md:
                texto = texto.rstrip() + "\n\n" + md
        salida.append((texto, nro))
    return salida


def _extraer_texto_archivo(ruta, nombre_archivo):
    """Documento COMPLETO (todas las páginas y hojas) en orden, con las tablas en Markdown
    (ver extraccion.py). Devuelve ([(texto, página)], total_páginas)."""
    ext = nombre_archivo.lower().rsplit(".", 1)[-1]

    if ext == "pdf":
        # Texto en el modo normal (respeta columnas) y, en las páginas con tablas con líneas,
        # la versión de pdfplumber con cada tabla en su lugar como Markdown.
        paginas = extraccion.mejorar_tablas_pdf(ruta, _cargar_pdf(ruta))
        paginas = _quitar_encabezados_repetidos(paginas)
        return paginas, len(paginas)
    if ext == "docx":
        bloques = extraccion.extraer_docx(ruta)
        return bloques, len(bloques)
    if ext == "xlsx":
        bloques = extraccion.extraer_xlsx(ruta)
        return bloques, len(bloques)
    if ext == "csv":
        bloques = extraccion.extraer_csv(ruta)
        return bloques, len(bloques)
    if ext in ("doc", "xls"):
        raise extraccion.FormatoNoSoportado(extraccion.mensaje_formato_antiguo(ext))
    raise extraccion.FormatoNoSoportado("Ese tipo de archivo no se puede analizar. Sube un PDF, Word (.docx), Excel (.xlsx) o CSV.")


def _tiene_contenido_sustantivo(texto):
    if len(texto) < 50:
        return False
    digitos = sum(1 for c in texto if c.isdigit())
    letras = sum(1 for c in texto if c.isalpha())
    return digitos >= 5 or letras >= 100


def _normalizar_texto(texto):
    """Minúsculas y sin tildes, para comparar palabras clave de forma robusta."""
    t = unicodedata.normalize("NFD", (texto or "").lower())
    return "".join(ch for ch in t if unicodedata.category(ch) != "Mn")


@lru_cache(maxsize=None)
def _patron_keyword(kw):
    """La palabra clave debe empezar en límite de palabra; las cortas (ti, tir, van, iso, erp...)
    también deben terminar en límite, para no coincidir dentro de 'estimar', 'activo', etc."""
    k = re.escape(_normalizar_texto(kw)).replace("\\ ", r"\s+")
    fin = r"(?!\w)" if len(kw) <= 4 else ""
    return re.compile(r"(?<!\w)" + k + fin)


def _hits_keywords(texto_norm, keywords):
    """3 puntos por palabra clave presente (+1 por repetición, hasta +2)."""
    puntos = 0
    for kw in keywords:
        n = len(_patron_keyword(kw).findall(texto_norm))
        if n:
            puntos += 3 + min(2, n - 1)
    return puntos


def _bonus_chunk(texto):
    digitos = sum(1 for c in texto if c.isdigit())
    return min(5, digitos // 20) + (2 if _tiene_contenido_sustantivo(texto) else 0)


def _puntuar_chunk(chunk, keywords, texto_norm=None):
    texto = texto_norm if texto_norm is not None else _normalizar_texto(chunk.get("content") or "")
    return _hits_keywords(texto, keywords) + _bonus_chunk(texto)


def _cargar_chunks_documento(document_id, tam_pagina=1000, max_total=30000):
    """Lee TODOS los fragmentos del documento, en orden de lectura (página, id).
    Supabase entrega como máximo 1000 filas por consulta, por eso se pagina."""
    filas_totales = []
    desde = 0
    while desde < max_total:
        resp = (supabase.table("document_chunks").select("id, content, page_number")
                .eq("document_id", document_id)
                .order("page_number").order("id")
                .range(desde, desde + tam_pagina - 1).execute())
        filas = resp.data or []
        filas_totales.extend(filas)
        if len(filas) < tam_pagina:
            break
        desde += tam_pagina
    return filas_totales


def _chunks_utiles(chunks):
    utiles = [c for c in chunks if _tiene_contenido_sustantivo(c.get("content") or "")]
    return utiles if len(utiles) >= 2 else chunks


def _preparar_chunks(chunks):
    todos = _chunks_utiles(chunks)
    textos = [_normalizar_texto(c.get("content") or "") for c in todos]
    bonus = [_bonus_chunk(t) for t in textos]
    return todos, textos, bonus


def _ranking_agente(textos, bonus, agente_key):
    """Índices de fragmentos ordenados de mejor a peor para el agente.
    Solo entran los que mencionan al menos una de sus palabras clave."""
    keywords = KEYWORDS_AGENTE.get(agente_key, [])
    puntuados = []
    for i, t in enumerate(textos):
        hits = _hits_keywords(t, keywords)
        if hits > 0:
            puntuados.append((-(hits + bonus[i]), i))
    puntuados.sort()
    return [i for _, i in puntuados]


def seleccionar_chunks_para_agente(document_id, agente_key, max_chunks=CHUNKS_POR_AGENTE, _chunks=None):
    chunks = _chunks if _chunks is not None else _cargar_chunks_documento(document_id)
    todos, textos, bonus = _preparar_chunks(chunks)
    if not todos:
        return []
    ranking = _ranking_agente(textos, bonus, agente_key)[:max_chunks]
    return [todos[i] for i in sorted(ranking)]


def _costo_chunk(c):
    return len(c.get("content") or "") + 16


def seleccionar_chunks_para_grupo(document_id, agentes_keys, max_chunks=CHUNKS_POR_GRUPO, max_chars=None):
    """Elige los fragmentos de la ola repartiendo el presupuesto de caracteres entre los
    agentes (uno por turno: el mejor de cada uno, luego el segundo mejor, etc.).
    Antes se tomaban los primeros 72 fragmentos y luego se recortaba por número de página,
    lo que dejaba fuera las páginas finales del informe."""
    presupuesto = int(max_chars or CONTEXTO_MAX_CHARS)
    todos, textos, bonus = _preparar_chunks(_cargar_chunks_documento(document_id))
    if not todos:
        return []
    rankings = [_ranking_agente(textos, bonus, k) for k in agentes_keys]
    posiciones = [0] * len(rankings)
    elegidos = set()
    usados = 0
    avanzo = True
    while avanzo and len(elegidos) < max_chunks:
        avanzo = False
        for n, ranking in enumerate(rankings):
            while posiciones[n] < len(ranking):
                i = ranking[posiciones[n]]
                posiciones[n] += 1
                if i in elegidos:
                    continue
                costo = _costo_chunk(todos[i])
                if usados + costo > presupuesto:
                    continue
                elegidos.add(i)
                usados += costo
                avanzo = True
                break
            if len(elegidos) >= max_chunks:
                break
    return [todos[i] for i in sorted(elegidos)]


def _reglas_base_analisis():
    """Reglas de verificación comunes (definidas en agentes.py). Se agregan UNA sola vez por
    prompt de ola. Si agentes.py ya las incrusta en cada rol, no se repiten."""
    ya_incluidas = getattr(_agentes_mod, "INCLUIR_REGLAS_BASE_ANALISIS",
                           getattr(_agentes_mod, "INCLUIR_REGLAS_BASE", False))
    if ya_incluidas:
        return ""
    return (getattr(_agentes_mod, "REGLAS_BASE_ANALISIS", "") or "").strip()


def _construir_prompt_grupo(agentes_keys, resumenes_previos=None, integrador=False):
    partes = []
    partes.append(
        "Eres un PANEL de analistas senior preparando a un Gerente General "
        "para una sesión de directorio. Debes responder como CADA UNO de los "
        "siguientes agentes especializados, manteniendo estrictamente su voz, "
        "su foco y sus criterios particulares."
    )
    partes.append("\n\nAGENTES EN ESTE PANEL:\n")
    for key in agentes_keys:
        config = obtener_agente(key)
        partes.append(f"\n### {key.upper()} — {config['nombre']}\n{config['rol_analisis']}\n")

    partes.append("""
REGLAS CRÍTICAS:

1. Cada agente responde SOLO desde su especialidad. NO mezcles voces.

2. PASO 1 — EVALÚA LA RELEVANCIA:
   Antes de generar hallazgos, pregúntate: "¿El documento contiene información
   sustantiva sobre MI especialidad?"

   - Si el documento es una tabla de sueldos, una carta corta o similar, NO hay info.
   - Si la respuesta es NO:
     * "resumen_ejecutivo": "El documento no contiene información sustantiva
       para el área de [tu especialidad]. Su contenido corresponde a [describe]."
     * "hallazgos": []
     * "senales": []
     * "omisiones": []
     * "preguntas": []
     * "recomendaciones": []
     * "score": 90
     NO INVENTES problemas.

3. PASO 2 — SI HAY INFORMACIÓN RELEVANTE:
   - resumen_ejecutivo: un párrafo de 5 a 8 líneas con las cifras concretas de tu área
     (montos, porcentajes, variaciones y períodos) y la página de donde salen
   - hallazgos: TODOS los hechos relevantes que el documento respalda (normalmente 3 a 8);
     cada descripción con el dato concreto (cifra, fecha, comparación) y su página
   - senales: SOLO situaciones que el documento respalda y que superan el umbral de tu
     especialidad. Si no hay ninguna, deja la lista vacía. NO rellenes para completar.
   - omisiones: SOLO información que realmente no aparece en los fragmentos entregados.
     Si el dato está en una tabla o nota, no es una omisión. Lista vacía si no hay.
   - preguntas: 3 a 6, concretas, indicando el dato o hecho que las motiva
   - recomendaciones: una por cada señal u omisión relevante (lista vacía si no hay)
   - score: 0-100 (orientativo)

4. NO uses markdown. Texto plano.

5. Basa tus hallazgos en CONTENIDO REAL. NO inventes cifras, fechas ni números de
   página. Cuando cites una página, usa solo las que aparecen como [Página N] en los
   fragmentos.

6. Las TABLAS vienen en formato Markdown: la línea "Tabla: ..." es su título, la primera fila
   son los encabezados y cada fila siguiente es un registro. Úsalas: cita el valor exacto de la
   fila y la columna correctas (ej.: "EBITDA 2024: MM$ 48.200 vs MM$ 41.900 en 2023, pág. 7")
   y compara los períodos cuando la tabla los trae. No confundas una columna con otra.

7. Sé COMPLETO y concreto: no resumas en exceso ni generalices. Usa los datos del documento
   (cifras, tablas, nombres, plazos) en vez de frases generales.

8. PLAZO de cada señal: complétalo SOLO si el documento indica una fecha, un vencimiento o un término
   explícito para ese riesgo (ej.: "el crédito vence en marzo de 2027", "deberá regularizarse en
   30 días"). Copia esa frase con su página en "plazo_evidencia" y clasifica "plazo" como
   "inmediato" (ya vencido, en curso o 3 meses o menos), "corto" (hasta 12 meses) o "mediano"
   (más de 12 meses). Si el documento no lo dice: "plazo": "no_determinado" y "plazo_evidencia": "".
   NO inventes ni estimes plazos.
""")

    partes.append(
        f"\nFECHA DE HOY: {datetime.now().strftime('%d/%m/%Y')}. Toma como fecha de corte la que indique el "
        "propio documento. Cualquier plazo que recomiendes debe ser POSTERIOR a esa fecha de corte y a hoy "
        "(nunca propongas un plazo que ya venció)."
    )
    reglas_base = _reglas_base_analisis()
    if reglas_base:
        partes.append("\nREGLAS DE VERIFICACIÓN COMUNES A TODOS LOS AGENTES:\n" + reglas_base + "\n")

    if resumenes_previos:
        if integrador:
            partes.append(
                "\n\nCONTEXTO: RESÚMENES Y SEÑALES PRINCIPALES DE LOS AGENTES YA ANALIZADOS "
                "(tu trabajo es cruzarlos entre sí y con los fragmentos; cita siempre qué agente "
                "o qué hecho respalda cada correlación y no inventes hallazgos que no estén aquí)\n"
            )
        else:
            partes.append("\n\nCONTEXTO: RESÚMENES DE AGENTES QUE YA ANALIZARON\n")
        for k, resumen in resumenes_previos.items():
            partes.append(f"\n[{k.upper()}] {resumen}\n")

    partes.append("\n\nRESPONDE ÚNICAMENTE CON ESTE JSON (una clave por agente):\n")
    ejemplo = {}
    for key in agentes_keys:
        ejemplo[key] = {
            "resumen_ejecutivo": "string",
            "hallazgos": [{"titulo": "string", "descripcion": "string"}],
            "senales": [{"titulo": "string", "descripcion": "string", "severidad": "crítica|alta|media|baja", "plazo": "inmediato|corto|mediano|no_determinado", "plazo_evidencia": "string"}],
            "omisiones": [{"descripcion": "string"}],
            "preguntas": [{"pregunta": "string"}],
            "recomendaciones": [{"descripcion": "string"}],
            "score": 0,
        }
    partes.append(json.dumps(ejemplo, indent=2, ensure_ascii=False))
    return "\n".join(partes)


def _construir_contexto_analisis(chunks):
    return "\n\n".join(
        f"[Página {c.get('page_number') or '?'}]\n{(c.get('content') or '')}"
        for c in chunks
    )


_ORDEN_SEV = {"crítica": 0, "alta": 1, "media": 2, "baja": 3}


def _norm_sev(valor):
    """Devuelve siempre 'crítica' | 'alta' | 'media' | 'baja'. Si el modelo copió la plantilla
    ('crítica|alta|media|baja') o escribió algo irreconocible, se trata como 'media'."""
    t = _normalizar_texto(str(valor or ""))
    if "|" in t:
        return "media"
    if "crit" in t:
        return "crítica"
    if "alt" in t:
        return "alta"
    if "baj" in t:
        return "baja"
    return "media"


def _calcular_score(resultado):
    """Score determinista: 100 menos una penalización por cada señal según su severidad.
    Sin señales = 90 (sin observaciones). Así el número siempre es coherente con lo que se muestra."""
    senales = [s for s in (resultado.get("senales") or []) if isinstance(s, dict)]
    if not senales:
        return SCORE_SIN_SENALES
    penal = sum(PENALIZACION_SEVERIDAD[_norm_sev(s.get("severidad"))] for s in senales)
    return max(SCORE_MINIMO, 100 - penal)


PLAZOS = ("inmediato", "corto", "mediano", "no_determinado")

# Urgencia = severidad × plazo (regla fija, documentada en el README). Sin plazo explícito en el
# documento, la urgencia queda "no_determinada": no se deduce solo de la severidad.
_URGENCIA = {
    "crítica": {"inmediato": "inmediata", "corto": "alta", "mediano": "moderada"},
    "alta": {"inmediato": "inmediata", "corto": "alta", "mediano": "moderada"},
    "media": {"inmediato": "alta", "corto": "moderada", "mediano": "baja"},
    "baja": {"inmediato": "moderada", "corto": "baja", "mediano": "baja"},
}


def _norm_plazo(valor, evidencia=None):
    """Plazo de una señal. Sin una frase del documento que lo respalde, queda "no_determinado"."""
    t = _normalizar_texto(str(valor or ""))
    if not str(evidencia or "").strip():
        return "no_determinado"
    if "inmed" in t:
        return "inmediato"
    if "corto" in t:
        return "corto"
    if "median" in t or "largo" in t:
        return "mediano"
    return "no_determinado"


def urgencia_de(severidad, plazo):
    return _URGENCIA.get(_norm_sev(severidad), {}).get(plazo, "no_determinada")


def _analisis_valido(r):
    """True si el análisis tiene contenido real (no es un dict vacío por una respuesta fallida)."""
    if not isinstance(r, dict):
        return False
    if str(r.get("resumen_ejecutivo") or "").strip():
        return True
    return any(r.get(k) for k in ("hallazgos", "senales", "omisiones", "preguntas", "recomendaciones"))


def _resumen_extendido(r):
    """Resumen corto + las 3 señales más graves, para que los integradores puedan correlacionar.
    No pasan las señales que el verificador marcó como sin respaldo o contradichas por el documento:
    los integradores (Riesgos y Estrategia) no deben construir correlaciones sobre hechos no respaldados."""
    partes = [str(r.get("resumen_ejecutivo") or "").strip()[:RESUMEN_PREVIO_CHARS]]
    senales = [s for s in (r.get("senales") or []) if isinstance(s, dict) and s.get("titulo")
               and (s.get("verificacion") or {}).get("estado") not in ("no_respaldada", "contradicha")]
    senales.sort(key=lambda s: _ORDEN_SEV[_norm_sev(s.get("severidad"))])
    top = [f"[{_norm_sev(s.get('severidad'))}] {str(s.get('titulo')).strip()[:90]}" for s in senales[:3]]
    if top:
        partes.append("Señales: " + "; ".join(top))
    return " ".join(p for p in partes if p)


def _normalizar_lista(lista, campo_principal):
    if not isinstance(lista, list):
        return []
    out = []
    for item in lista:
        if isinstance(item, dict):
            out.append(item)
        elif isinstance(item, str):
            out.append({campo_principal: item.strip()})
        else:
            out.append({campo_principal: str(item)})
    return out


def _limpiar_unicode(texto):
    """Solo reemplaza caracteres Unicode problemáticos. NO toca markdown."""
    if not isinstance(texto, str):
        return str(texto)
    reemplazos = {
        "\u2011": "-", "\u2013": "-", "\u2014": "-", "\u2015": "-",
        "\u2022": "*", "\u25aa": "*", "\u25a0": "*", "\u25cf": "*", "\u25e6": "*",
        "\u2192": "->", "\u2190": "<-",
        "\u2264": "<=", "\u2265": ">=", "\u2260": "!=",
        "\u00a0": " ",
        "\u2018": "'", "\u2019": "'",
        "\u201c": '"', "\u201d": '"',
        "\u2026": "...",
        "\u2122": "(TM)", "\u00ae": "(R)", "\u00a9": "(C)",
    }
    for k, v in reemplazos.items():
        texto = texto.replace(k, v)
    return texto.strip()


def _limpiar_markdown(texto):
    """Limpieza completa (Unicode + markdown). Para ALMACENAMIENTO."""
    if not isinstance(texto, str):
        return str(texto)
    texto = _limpiar_unicode(texto)
    texto = texto.replace("**", "").replace("__", "")
    texto = texto.replace(" -- ", " - ")
    texto = re.sub(r'^\s*#+\s*', '', texto, flags=re.M)
    return texto.strip()


def _esc_html(s):
    """Escapa SOLO < > y &. Las tildes se convierten al final del pipeline."""
    if not isinstance(s, str):
        return str(s)
    s = s.replace("\u25a0", "").replace("\u3010", "(").replace("\u3011", ")")
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _esc_html_ligero(s):
    """Escapa < > & pero permite <b>, <i>, <br/>. NO convierte tildes."""
    if not isinstance(s, str):
        return str(s)
    s = s.replace("<b>", "\x00B\x00").replace("</b>", "\x00/B\x00")
    s = s.replace("<i>", "\x00I\x00").replace("</i>", "\x00/I\x00")
    s = s.replace("<br>", "\x00BR\x00").replace("<br/>", "\x00BR\x00")
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    s = s.replace("\x00B\x00", "<b>").replace("\x00/B\x00", "</b>")
    s = s.replace("\x00I\x00", "<i>").replace("\x00/I\x00", "</i>")
    s = s.replace("\x00BR\x00", "<br/>")
    return s


def _entidades_para_pdf(html):
    """Barrido FINAL del HTML antes de generar el PDF.
    Convierte tildes a entidades y elimina caracteres raros.
    Se llama UNA SOLA VEZ al final."""
    if not isinstance(html, str):
        return html

    html = html.replace("\u2011", "-").replace("\u2010", "-")
    html = html.replace("\u2012", "-").replace("\u2013", "-")
    html = html.replace("\u2014", "-").replace("\u2015", "-")
    html = html.replace("\u2022", "&bull;").replace("\u2023", "&bull;")
    html = html.replace("\u25aa", "&bull;").replace("\u25a0", "&bull;")
    html = html.replace("\u25cf", "&bull;").replace("\u25e6", "&bull;")
    html = html.replace("\u2192", "-&gt;").replace("\u2190", "&lt;-")
    html = html.replace("\u2264", "&lt;=").replace("\u2265", "&gt;=").replace("\u2260", "!=")
    html = html.replace("\u00a0", " ").replace("\u2026", "...")
    html = html.replace("\u2122", "(TM)").replace("\u00ae", "(R)").replace("\u00a9", "(C)")
    html = html.replace("\u2018", "'").replace("\u2019", "'")
    html = html.replace("\u201c", '"').replace("\u201d", '"')

    reemplazos_acentos = {
        "á": "&aacute;", "é": "&eacute;", "í": "&iacute;", "ó": "&oacute;", "ú": "&uacute;",
        "Á": "&Aacute;", "É": "&Eacute;", "Í": "&Iacute;", "Ó": "&Oacute;", "Ú": "&Uacute;",
        "à": "&agrave;", "è": "&egrave;", "ì": "&igrave;", "ò": "&ograve;", "ù": "&ugrave;",
        "À": "&Agrave;", "È": "&Egrave;", "Ì": "&Igrave;", "Ò": "&Ograve;", "Ù": "&Ugrave;",
        "ä": "&auml;", "ë": "&euml;", "ï": "&iuml;", "ö": "&ouml;", "ü": "&uuml;",
        "Ä": "&Auml;", "Ë": "&Euml;", "Ï": "&Iuml;", "Ö": "&Ouml;", "Ü": "&Uuml;",
        "ñ": "&ntilde;", "Ñ": "&Ntilde;",
        "ç": "&ccedil;", "Ç": "&Ccedil;",
        "¿": "&iquest;", "¡": "&iexcl;",
        "º": "&ordm;", "ª": "&ordf;",
    }
    for k, v in reemplazos_acentos.items():
        html = html.replace(k, v)

    html = re.sub(r'[\x80-\xff]', '', html)
    return html


def _normalizar_resultado_analisis(resultado):
    if not isinstance(resultado, dict):
        resultado = {}
    resultado["hallazgos"] = _normalizar_lista(resultado.get("hallazgos"), "titulo")
    resultado["senales"] = _normalizar_lista(resultado.get("senales"), "titulo")
    resultado["omisiones"] = _normalizar_lista(resultado.get("omisiones"), "descripcion")
    resultado["preguntas"] = _normalizar_lista(resultado.get("preguntas"), "pregunta")
    resultado["recomendaciones"] = _normalizar_lista(resultado.get("recomendaciones"), "descripcion")
    resultado["resumen_ejecutivo"] = _limpiar_markdown(resultado.get("resumen_ejecutivo", ""))
    for lista in ["hallazgos", "senales", "omisiones", "preguntas", "recomendaciones"]:
        for item in resultado[lista]:
            for k, v in list(item.items()):
                if isinstance(v, str):
                    item[k] = _limpiar_markdown(v)
    for s in resultado["senales"]:
        s["severidad"] = _norm_sev(s.get("severidad"))
        s["plazo"] = _norm_plazo(s.get("plazo"), s.get("plazo_evidencia"))
        s["plazo_evidencia"] = str(s.get("plazo_evidencia") or "").strip()[:300] if s["plazo"] != "no_determinado" else ""
        s["urgencia"] = urgencia_de(s["severidad"], s["plazo"])
    score = resultado.get("score", 70)
    try:
        score = int(score)
    except (ValueError, TypeError):
        score = 70
    score = max(0, min(100, score))
    if SCORE_DESDE_SENALES:
        resultado["score_modelo"] = score
        score = _calcular_score(resultado)
    resultado["score"] = score
    return resultado

def _partir_fila_markdown(linea):
    linea = linea.strip()
    if linea.startswith("|"): linea = linea[1:]
    if linea.endswith("|"): linea = linea[:-1]
    return [c.strip() for c in linea.split("|")]


def _celda_md_a_html(texto):
    """Convierte **bold** e *italic* dentro de una celda de tabla a HTML."""
    if not isinstance(texto, str):
        return str(texto)
    texto = texto.replace("<br>", " ").replace("<br/>", " ").replace("\n", " ")
    texto = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', texto)
    texto = re.sub(r'(?<!\*)\*([^*\n]+?)\*(?!\*)', r'<i>\1</i>', texto)
    return _esc_html_ligero(texto)


def _markdown_tablas_a_html(texto):
    """Convierte tablas markdown a HTML con atributos clásicos para xhtml2pdf."""
    if not isinstance(texto, str) or "|" not in texto:
        return texto

    lineas = texto.split("\n")
    salida = []
    i = 0

    while i < len(lineas):
        linea = lineas[i].strip()

        es_tabla = (
            "|" in linea
            and i + 1 < len(lineas)
            and re.match(r'^\s*\|?[\s\-:|]+\|?\s*$', lineas[i + 1])
            and "-" in lineas[i + 1]
        )

        if es_tabla:
            filas = []
            cabecera = _partir_fila_markdown(linea)
            j = i + 2
            while j < len(lineas) and "|" in lineas[j]:
                fila = _partir_fila_markdown(lineas[j])
                if fila:
                    filas.append(fila)
                j += 1

            if cabecera:
                html = '<table border="0" cellpadding="3" cellspacing="0" style="width:100%;margin:4px 0 8px 0;font-size:8.5pt;">'
                html += '<thead><tr bgcolor="#1B2F4B">'
                for col in cabecera:
                    html += f'<th style="color:#fff;text-align:left;padding:3px 5px;font-size:8pt;">{_celda_md_a_html(col)}</th>'
                html += '</tr></thead><tbody>'
                for idx, fila in enumerate(filas):
                    bg = "#ffffff" if idx % 2 == 0 else "#F3F5F8"
                    html += f'<tr bgcolor="{bg}">'
                    for celda in fila:
                        html += f'<td style="padding:3px 5px;color:#2B2F36;border-bottom:0.5pt solid #C9D0DA;vertical-align:top;">{_celda_md_a_html(celda)}</td>'
                    html += '</tr>'
                html += '</tbody></table>'
                salida.append(html)
                i = j
                continue

        salida.append(linea)
        i += 1

    return "\n".join(salida)


def _render_markdown_a_html(texto):
    """Convierte markdown a HTML. NO usa _limpiar_markdown para no perder
    los headers y bold markers antes de procesarlos."""
    if not isinstance(texto, str):
        return str(texto)

    texto = _limpiar_unicode(texto)

    if re.search(r'\|\s*[\-:]+\s*\|', texto):
        texto = _markdown_tablas_a_html(texto)

    lineas = texto.split("\n")
    salida = []
    en_lista_ul = False
    en_lista_ol = False

    def cerrar_listas():
        nonlocal en_lista_ul, en_lista_ol
        if en_lista_ul:
            salida.append("</ul>")
            en_lista_ul = False
        if en_lista_ol:
            salida.append("</ol>")
            en_lista_ol = False

    for linea in lineas:
        l = linea.rstrip()
        ls = l.strip()

        if any(ls.startswith(t) for t in ["<table", "</table", "<thead", "</thead", "<tbody", "</tbody", "<tr", "</tr", "<th", "</th", "<td", "</td"]):
            cerrar_listas()
            salida.append(l)
            continue

        m = re.match(r'^(\s*)(#{1,6})\s+(.+)$', l)
        if m:
            cerrar_listas()
            nivel = len(m.group(2))
            size = {1: 14, 2: 13, 3: 12, 4: 11, 5: 10, 6: 10}.get(nivel, 11)
            titulo = re.sub(r'\*\*(.+?)\*\*', r'\1', m.group(3))
            salida.append(
                f'<div style="font-size:{size}pt;font-weight:700;color:#1B2F4B;'
                f'margin:14px 0 6px;letter-spacing:0.3px;">{_esc_html_ligero(titulo)}</div>'
            )
            continue

        if re.match(r'^[-*_]{3,}$', ls):
            cerrar_listas()
            salida.append('<hr style="border:none;border-top:1px solid #ddd;margin:12px 0;"/>')
            continue

        if ls.endswith(":") and len(ls) > 5 and ls.upper() == ls and any(c.isalpha() for c in ls):
            cerrar_listas()
            salida.append(
                f'<div style="font-size:10pt;font-weight:700;color:#1B2F4B;'
                f'letter-spacing:1px;margin:12px 0 6px;">{_esc_html_ligero(ls)}</div>'
            )
            continue

        m = re.match(r'^\s*[\-\*]\s+(.+)$', l)
        if m:
            if en_lista_ol:
                cerrar_listas()
            if not en_lista_ul:
                salida.append('<ul style="margin:6px 0 10px 22px;padding:0;">')
                en_lista_ul = True
            contenido = m.group(1)
            contenido = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', contenido)
            contenido = re.sub(r'(?<!\*)\*([^*\n]+?)\*(?!\*)', r'<i>\1</i>', contenido)
            salida.append(f'<li style="margin-bottom:5px;color:#222;line-height:1.55;">{_esc_html_ligero(contenido)}</li>')
            continue

        m = re.match(r'^\s*(\d+)\.\s+(.+)$', l)
        if m:
            if en_lista_ul:
                cerrar_listas()
            if not en_lista_ol:
                salida.append('<ol style="margin:6px 0 10px 22px;padding:0;">')
                en_lista_ol = True
            contenido = m.group(2)
            contenido = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', contenido)
            contenido = re.sub(r'(?<!\*)\*([^*\n]+?)\*(?!\*)', r'<i>\1</i>', contenido)
            salida.append(f'<li style="margin-bottom:5px;color:#222;line-height:1.55;">{_esc_html_ligero(contenido)}</li>')
            continue

        if not ls:
            cerrar_listas()
            salida.append('<div style="height:6px;"></div>')
            continue

        cerrar_listas()
        l2 = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', l)
        l2 = re.sub(r'(?<!\*)\*([^*\n]+?)\*(?!\*)', r'<i>\1</i>', l2)
        salida.append(f'<p style="margin:6px 0;color:#222;line-height:1.55;">{_esc_html_ligero(l2)}</p>')

    cerrar_listas()
    return "\n".join(salida)

def _resumenes_previos_para_grupo(document_id, idx_grupo, memoria=None):
    """Resúmenes de los agentes de las olas ANTERIORES (desde la base de datos, más lo recién
    calculado en memoria). Las olas integradoras reciben además sus señales principales."""
    grupo = GRUPOS_ANALISIS[idx_grupo]
    if not grupo.get("recibe_resumenes"):
        return None
    previos = [k for g in GRUPOS_ANALISIS[:idx_grupo] for k in g["agentes"]]
    if not previos:
        return None
    guardados = _obtener_todos_los_analisis(document_id)
    if memoria:
        guardados = {**guardados, **memoria}
    extendido = bool(grupo.get("resumen_extendido"))
    out = {}
    for k in previos:
        r = guardados.get(k)
        if not _analisis_valido(r):
            continue
        if extendido:
            txt = _resumen_extendido(r)
        else:
            txt = str(r.get("resumen_ejecutivo") or "").strip()[:RESUMEN_PREVIO_CHARS]
        if txt:
            out[k] = txt
    return out or None


def _partes_con_solape(chunks, presupuesto, solape=2):
    """Divide los fragmentos (en orden de lectura) en partes que caben en el presupuesto de
    caracteres. Cada parte repite los últimos `solape` fragmentos de la anterior para no perder
    el contexto entre una parte y otra."""
    partes, actual, usado = [], [], 0
    for c in chunks:
        costo = _costo_chunk(c)
        if actual and usado + costo > presupuesto:
            partes.append(actual)
            actual = actual[-solape:] if solape > 0 else []
            usado = sum(_costo_chunk(x) for x in actual)
        actual.append(c)
        usado += costo
    if actual:
        partes.append(actual)
    return partes


def _ejemplo_json_panel(agentes_keys):
    return json.dumps({key: {
        "resumen_ejecutivo": "string",
        "hallazgos": [{"titulo": "string", "descripcion": "string"}],
        "senales": [{"titulo": "string", "descripcion": "string", "severidad": "crítica|alta|media|baja", "plazo": "inmediato|corto|mediano|no_determinado", "plazo_evidencia": "string"}],
        "omisiones": [{"descripcion": "string"}],
        "preguntas": [{"pregunta": "string"}],
        "recomendaciones": [{"descripcion": "string"}],
        "score": 0,
    } for key in agentes_keys}, indent=2, ensure_ascii=False)


def _prompt_combinar(agentes_keys):
    return ("Eres el mismo panel de analistas senior. El documento era largo y se analizó POR PARTES: "
            "recibirás los análisis parciales (JSON) de cada parte, para los mismos agentes. Combínalos "
            "en UN análisis final por agente:\n"
            "- Une hallazgos, señales, preguntas y recomendaciones de todas las partes, sin duplicar.\n"
            "- Conserva TODAS las cifras, comparaciones y páginas citadas; no resumas en exceso.\n"
            "- Una omisión de una parte NO es omisión si otra parte trae ese dato: elimínala.\n"
            "- El resumen_ejecutivo integra el documento completo (5 a 8 líneas, con cifras).\n"
            "- No inventes nada que no esté en los análisis parciales. Texto plano, sin markdown.\n\n"
            "RESPONDE ÚNICAMENTE CON ESTE JSON (una clave por agente):\n" + _ejemplo_json_panel(agentes_keys))


def _clave_item(item):
    texto = " ".join(str(item.get(k) or "") for k in ("titulo", "pregunta", "descripcion"))
    return _normalizar_texto(texto)[:90]


def _combinar_parciales(parciales, agentes_keys):
    """Respaldo si la IA no pudo combinar: une las listas sin duplicar y junta los resúmenes."""
    final = {}
    for key in agentes_keys:
        partes = [p.get(key) for p in parciales if isinstance(p, dict) and isinstance(p.get(key), dict)]
        if not partes:
            continue
        resumenes = [str(x.get("resumen_ejecutivo") or "").strip() for x in partes]
        r = {"resumen_ejecutivo": " ".join(dict.fromkeys(t for t in resumenes if t))}
        for lista in ("hallazgos", "senales", "omisiones", "preguntas", "recomendaciones"):
            vistos, items = set(), []
            for x in partes:
                for it in (x.get(lista) or []):
                    if isinstance(it, dict):
                        k = _clave_item(it)
                        if k and k not in vistos:
                            vistos.add(k)
                            items.append(it)
            r[lista] = items
        scores = [x.get("score") for x in partes if isinstance(x.get("score"), (int, float))]
        r["score"] = min(scores) if scores else 70
        final[key] = r
    return final


def _analizar_por_partes(partes, prompt_sistema, agentes_keys, max_tokens):
    """Analiza cada parte del documento y combina los resultados en un análisis final."""
    parciales, n = [], len(partes)
    for i, parte in enumerate(partes, 1):
        paginas = sorted({c.get("page_number") for c in parte if c.get("page_number")})
        rango = f"páginas {paginas[0]} a {paginas[-1]}" if paginas else "sin número de página"
        usuario = (f"PARTE {i} DE {n} del documento ({rango}). Analiza lo que aparece en estos fragmentos; "
                   "las otras partes se analizan por separado y después se combinan, así que no marques como "
                   "omisión algo que podría estar en otra parte.\n\n"
                   f"Fragmentos del documento:\n\n{_construir_contexto_analisis(parte)}\n\nDevuelve el JSON del panel.")
        try:
            raw = llamar_llm_analisis(prompt_sistema=prompt_sistema, prompt_usuario=usuario,
                                      temperatura=0.1, max_tokens=max_tokens, json_mode=True)
            data = parsear_json_respuesta(raw)
            if isinstance(data, dict):
                parciales.append(data)
        except Exception as e:  # noqa: BLE001 - una parte fallida no bota el análisis
            print(f"[PARTES] La parte {i}/{n} falló: {e}", flush=True)
    if not parciales:
        raise Exception("Ninguna parte del documento se pudo analizar")
    print(f"[PARTES] {len(parciales)}/{n} partes analizadas para {agentes_keys}; combinando", flush=True)
    if len(parciales) == 1:
        return json.dumps(parciales[0], ensure_ascii=False)
    try:
        return llamar_llm_analisis(prompt_sistema=_prompt_combinar(agentes_keys),
                                   prompt_usuario=json.dumps(parciales, ensure_ascii=False),
                                   temperatura=0.1, max_tokens=max_tokens, json_mode=True)
    except Exception as e:  # noqa: BLE001
        print(f"[PARTES] No se pudieron combinar con IA ({e}); se combinan por código", flush=True)
        return json.dumps(_combinar_parciales(parciales, agentes_keys), ensure_ascii=False)


def _fragmentos_para_verificar(resultados, chunks, maximo=10):
    """Para revisar las señales altas y críticas, los fragmentos que más se relacionan con ellas
    (palabras, cifras y páginas citadas), en vez de los primeros del documento."""
    if len(chunks) <= maximo:
        return chunks
    terminos, paginas = set(), set()
    for r in resultados.values():
        for sen in (r.get("senales") or []):
            if not isinstance(sen, dict) or sen.get("severidad") not in ("crítica", "alta"):
                continue
            texto = _normalizar_texto(f"{sen.get('titulo', '')} {sen.get('descripcion', '')}")
            terminos.update(re.findall(r"[a-z0-9][a-z0-9.,%]{3,}", texto))
            paginas.update(int(m) for m in re.findall(r"pag(?:ina)?\.? ?(\d+)", texto))
    if not terminos:
        return chunks[:maximo]
    puntaje = []
    for i, c in enumerate(chunks):
        t = _normalizar_texto(c.get("content") or "")
        p = sum(1 for x in terminos if x in t) + (3 if c.get("page_number") in paginas else 0)
        puntaje.append((-p, i))
    elegidos = sorted(i for _, i in sorted(puntaje)[:maximo])
    return [chunks[i] for i in elegidos]


def _dividir_y_analizar(document_id, agentes_keys, resumenes_previos, grupo):
    """Si la respuesta del panel no se puede leer, se reintenta en dos mitades."""
    mitad = max(1, len(agentes_keys) // 2)
    resultados, errores = {}, []
    for sub in (agentes_keys[:mitad], agentes_keys[mitad:]):
        if not sub:
            continue
        r, err = _analizar_grupo(document_id, sub, resumenes_previos, grupo, _reintento=True)
        resultados.update(r)
        if err:
            errores.append(err)
    return resultados, ("; ".join(errores) if errores else None)


def _analizar_grupo(document_id, agentes_keys, resumenes_previos=None, grupo=None, _reintento=False):
    grupo = grupo or {}
    if not REINTENTAR_ANALISIS:
        _reintento = True
    try:
        # Todo lo relevante para estos agentes (hasta ANALISIS_MAX_PARTES llamados de contexto).
        presupuesto = int(grupo.get("contexto_chars") or CONTEXTO_MAX_CHARS)
        chunks = seleccionar_chunks_para_grupo(document_id, agentes_keys,
                                               max_chars=presupuesto * max(1, ANALISIS_MAX_PARTES))
        if not chunks:
            return {}, "Sin fragmentos"
        if ANALISIS_MAX_PARTES > 1:
            partes = _partes_con_solape(chunks, presupuesto, ANALISIS_SOLAPE_FRAGMENTOS)
        else:
            partes = [chunks]
        prompt_sistema = _construir_prompt_grupo(
            agentes_keys, resumenes_previos, integrador=bool(grupo.get("resumen_extendido")))
        max_tokens = grupo.get("max_tokens", MAX_TOKENS_GRUPO)
        if len(partes) == 1:
            contexto = _construir_contexto_analisis(chunks)
            prompt_usuario = f"Fragmentos del documento:\n\n{contexto}\n\nDevuelve el JSON del panel."
            respuesta_raw = llamar_llm_analisis(
                prompt_sistema=prompt_sistema, prompt_usuario=prompt_usuario,
                temperatura=0.1, max_tokens=max_tokens, json_mode=True,
            )
        else:
            # El documento no cabe en un llamado: se analiza por partes y se combina (no se corta).
            print(f"[GRUPO] {agentes_keys}: {len(chunks)} fragmentos en {len(partes)} partes", flush=True)
            respuesta_raw = _analizar_por_partes(partes, prompt_sistema, agentes_keys, max_tokens)
    except Exception as e:
        print(f"[GRUPO] Error: {e}", flush=True)
        return {}, str(e)

    try:
        data = parsear_json_respuesta(respuesta_raw)
        if not isinstance(data, dict):
            raise ValueError("la respuesta no es un objeto JSON")
    except Exception as e:
        print(f"[GRUPO] JSON ilegible ({agentes_keys}): {e}", flush=True)
        if len(agentes_keys) > 1 and not _reintento:
            return _dividir_y_analizar(document_id, agentes_keys, resumenes_previos, grupo)
        return {}, f"Respuesta ilegible: {e}"

    data_min = {str(k).lower().strip(): v for k, v in data.items()}
    resultados, faltan = {}, []
    for key in agentes_keys:
        r = data_min.get(key)
        if r is None and len(agentes_keys) == 1 and "resumen_ejecutivo" in data:
            r = data  
        if not _analisis_valido(r):
            faltan.append(key)
            continue
        resultados[key] = _normalizar_resultado_analisis(r)
    if resultados:
        _verificar_senales_grupo(resultados, chunks, document_id)
    for key, r in resultados.items():
        _guardar_analisis(document_id, key, r)

    error = None
    if faltan:
        print(f"[GRUPO] Sin respuesta de: {faltan}", flush=True)
        if not _reintento:
            extra, error = _analizar_grupo(document_id, faltan, resumenes_previos, grupo, _reintento=True)
            resultados.update(extra)
            faltan = [k for k in faltan if k not in extra]
            if not faltan:
                error = None
        if faltan and not error:
            error = "Sin respuesta válida de: " + ", ".join(faltan)
    return resultados, error


def _recalcular_score(r):
    if SCORE_DESDE_SENALES and isinstance(r, dict):
        r["score"] = _calcular_score(r)
    return r


def _fragmentos_verificador(document_id, resultados, chunks):
    elegidos = _fragmentos_para_verificar(resultados, chunks)
    return completar_tablas(document_id, elegidos) if document_id else elegidos


def _verificar_senales_grupo(resultados, chunks, document_id=None):
    """Frente B en el análisis: solo las señales de severidad alta o crítica pasan por el verificador
    (una llamada por ola, con otro modelo). Una señal contradicha por el documento baja a 'baja'."""
    if not verificador.VERIFICAR_ANALISIS:
        return None
    try:
        resumen = verificador.verificar_senales(resultados, chunks,
                                                fragmentos_ia=_fragmentos_verificador(document_id, resultados, chunks))
    except Exception as e:
        print(f"[VERIFICADOR] No se pudieron verificar las señales: {e}", flush=True)
        return None
    for r in resultados.values():
        for sg in (r.get("senales") or []):
            if isinstance(sg, dict):  # el verificador pudo bajar la severidad: la urgencia se recalcula
                sg["urgencia"] = urgencia_de(sg.get("severidad"), sg.get("plazo") or "no_determinado")
        _recalcular_score(r)
        r["verificacion"] = {**verificador.resumen_por_agente(r), "modelo": resumen.get("modelo"),
                             "fecha": datetime.now().isoformat(timespec="seconds")}
    if resumen.get("revisadas"):
        print(f"[VERIFICADOR] Señales revisadas: {resumen}", flush=True)
    return resumen


def ejecutar_analisis_completo(document_id, on_progreso=None, solo_reintentables=False):
    memoria = {}
    completados = 0
    total = len(TODOS_LOS_AGENTES)
    existentes_diag = _leer_diagnosticos(document_id)
    analisis_previos = _obtener_todos_los_analisis(document_id)
    _actualizar_diagnosticos(document_id, [
        {
            "document_id": document_id,
            "agente": key,
            "estado": "listo" if _analisis_valido(analisis_previos.get(key)) else (
                "sin_evidencia" if solo_reintentables and (existentes_diag.get(key) or {}).get("estado") == "sin_evidencia" else "pendiente"),
            "codigo_error": (existentes_diag.get(key) or {}).get("codigo_error") if solo_reintentables and (existentes_diag.get(key) or {}).get("estado") == "sin_evidencia" else None,
            "mensaje": (existentes_diag.get(key) or {}).get("mensaje") if solo_reintentables and (existentes_diag.get(key) or {}).get("estado") == "sin_evidencia" else None,
            "intentos": int((existentes_diag.get(key) or {}).get("intentos", 0)) + (
                0 if _analisis_valido(analisis_previos.get(key)) or (solo_reintentables and (existentes_diag.get(key) or {}).get("estado") == "sin_evidencia") else 1),
            "reintentable": False if _analisis_valido(analisis_previos.get(key)) or (solo_reintentables and (existentes_diag.get(key) or {}).get("estado") == "sin_evidencia") else True,
        }
        for key in TODOS_LOS_AGENTES
    ])
    for i, grupo in enumerate(GRUPOS_ANALISIS):
        agentes_a_analizar = []
        for key in grupo["agentes"]:
            existente = _obtener_analisis_guardado(document_id, key)
            if _analisis_valido(existente):
                memoria[key] = existente
                completados += 1
            elif solo_reintentables and (existentes_diag.get(key) or {}).get("estado") == "sin_evidencia":
                continue
            else:
                agentes_a_analizar.append(key)
        if not agentes_a_analizar:
            if on_progreso: on_progreso(completados, total)
            continue
        resumenes_para_prompt = _resumenes_previos_para_grupo(document_id, i, memoria)
        print(f"[ANALISIS] {grupo['nombre']} ({i+1}/{len(GRUPOS_ANALISIS)}): {agentes_a_analizar}", flush=True)
        resultados, error = _analizar_grupo(document_id, agentes_a_analizar, resumenes_para_prompt, grupo)
        for key, r in resultados.items():
            memoria[key] = r
            completados += 1
            _actualizar_diagnosticos(document_id, [{
                "document_id": document_id, "agente": key, "estado": "listo",
                "codigo_error": None, "mensaje": None, "reintentable": False,
            }])
            print(f"[ANALISIS] {key} OK (score {r.get('score')})", flush=True)
        if error:
            print(f"[ANALISIS] {grupo['nombre']}: {error}", flush=True)
        pendientes = [key for key in agentes_a_analizar if key not in resultados]
        if pendientes:
            codigo, mensaje, reintentable = _clasificar_error_agente(error)
            estado = "sin_evidencia" if codigo == "SIN_FRAGMENTOS" else "error"
            _actualizar_diagnosticos(document_id, [{
                "document_id": document_id, "agente": key, "estado": estado,
                "codigo_error": codigo, "mensaje": mensaje, "reintentable": reintentable,
            } for key in pendientes])
        if on_progreso: on_progreso(completados, total)
        if i < len(GRUPOS_ANALISIS) - 1:
            time.sleep(PAUSA_ENTRE_GRUPOS)
    return completados, total


def _clasificar_error_agente(error):
    """Convierte errores internos en códigos y mensajes breves aptos para mostrar en la app."""
    texto = str(error or "").lower()
    if "sin fragmentos" in texto or "no se encontraron fragmentos" in texto:
        return "SIN_FRAGMENTOS", "No se encontraron fragmentos disponibles para este agente en el documento.", False
    if any(x in texto for x in ("429", "rate limit", "too many requests", "límite de solicitudes")):
        return "API_RATE_LIMIT", "El proveedor de IA limitó temporalmente las solicitudes. Puedes reintentar más tarde.", True
    if any(x in texto for x in ("401", "403", "unauthorized", "forbidden", "api key", "authentication")):
        return "API_AUTH", "El proveedor de IA rechazó la autenticación. Revisa la configuración de la API en el servidor.", True
    if any(x in texto for x in ("timeout", "timed out", "read timed out", "tiempo de espera")):
        return "API_TIMEOUT", "La solicitud al proveedor de IA excedió el tiempo de espera.", True
    if any(x in texto for x in ("connecterror", "connection", "network", "disconnected", "remoteprotocol")):
        return "API_CONNECTION", "No se pudo establecer conexión con el proveedor de IA.", True
    if any(x in texto for x in ("supabase", "postgrest", "postgres", "database", "document_chunks")):
        return "BACKEND_DATABASE", "El servidor no pudo recuperar o guardar datos del análisis en la base de datos.", True
    if any(x in texto for x in ("internal server error", "traceback", "attributeerror", "keyerror", "typeerror")):
        return "BACKEND_ERROR", "El servidor encontró un error interno al ejecutar este análisis.", True
    if "ilegible" in texto or "json" in texto or "respuesta válida" in texto:
        return "RESPUESTA_INVALIDA", "El proveedor respondió, pero el contenido no tuvo el formato esperado.", True
    if not error:
        return "SIN_RESULTADO", "El agente no devolvió un resultado. No quedó un detalle técnico para esta ejecución.", True
    return "ERROR_ANALISIS", "El análisis del agente falló. Revisa los registros del servidor para ver el detalle técnico.", True


def _leer_diagnosticos(document_id):
    """Carga diagnósticos guardados; usa la caché local si Supabase no está disponible."""
    try:
        resp = (supabase.table("analisis_diagnosticos")
                .select("document_id, agente, estado, codigo_error, mensaje, intentos, reintentable, actualizado_en")
                .eq("document_id", document_id).execute())
        filas = resp.data or []
        if filas:
            cache = diagnosticos_en_memoria.setdefault(document_id, {})
            cache.update({row["agente"]: row for row in filas})
            return {row["agente"]: row for row in filas}
    except Exception as e:
        print(f"[DIAGNOSTICOS] No se pudieron leer de Supabase: {e}", flush=True)
    return diagnosticos_en_memoria.get(document_id, {})


def _actualizar_diagnosticos(document_id, filas):
    """Guarda resultados por agente en Supabase y los conserva en memoria como respaldo temporal."""
    if not filas:
        return
    cache = diagnosticos_en_memoria.setdefault(document_id, {})
    anteriores = cache if cache else _leer_diagnosticos(document_id)
    normalizadas = []
    for fila in filas:
        anterior = anteriores.get(fila["agente"], {})
        registro = {**anterior, **fila, "document_id": document_id,
                    "actualizado_en": datetime.now().isoformat(timespec="seconds")}
        registro.setdefault("intentos", int(anterior.get("intentos", 0)))
        registro.setdefault("reintentable", False)
        cache[fila["agente"]] = registro
        normalizadas.append(registro)
    try:
        supabase.table("analisis_diagnosticos").upsert(normalizadas, on_conflict="document_id,agente").execute()
    except Exception as e:
        print(f"[DIAGNOSTICOS] No se pudieron guardar en Supabase: {e}", flush=True)


def _procesar_documento_bg(document_id, ruta_temporal, nombre_archivo):
    try:
        progreso_documentos[document_id]["estado"] = "Leyendo archivo"
        bloques, total_paginas = _extraer_texto_archivo(ruta_temporal, nombre_archivo)
        guardar_documento(document_id, nombre_archivo, total_paginas)
        progreso_documentos[document_id]["estado"] = "Generando chunks"
        # Fragmentos que respetan las tablas (no se parten sin repetir título y encabezado).
        items = []
        for texto, pagina in bloques:
            if not texto.strip(): continue
            for sub in extraccion.dividir_en_fragmentos(texto):
                if sub.strip():
                    items.append({"content": sub.strip(), "page_number": pagina})
        # Cada tabla también se guarda completa, para que el chat y el verificador no la vean en trozos.
        guardar_tablas_documento(document_id, bloques)
        total_items = len(items)
        estimado_embed = int(total_items * SEGUNDOS_POR_CHUNK_EMBEDDING) + 5
        estimado_analisis = len(GRUPOS_ANALISIS) * (SEGUNDOS_POR_GRUPO + PAUSA_ENTRE_GRUPOS)
        progreso_documentos[document_id].update({
            "fase": "embeddings", "total": total_items, "procesados": 0,
            "errores": 0, "estado": "Procesando",
            "estimado_seg": estimado_embed + estimado_analisis,
        })
        cantidad_ok = 0
        cantidad_err = 0
        inicio = time.time()
        for i in range(0, total_items, TAMANO_LOTE_EMBEDDING):
            lote = items[i:i + TAMANO_LOTE_EMBEDDING]
            textos = [it["content"] for it in lote]
            try:
                embeddings = generar_embeddings_batch(textos)
                items_con_emb = [
                    {"content": it["content"], "page_number": it["page_number"], "embedding": emb, "orden": i + k}
                    for k, (it, emb) in enumerate(zip(lote, embeddings))
                ]
                guardar_chunks_batch(document_id, items_con_emb)
                cantidad_ok += len(items_con_emb)
                for _ in range(len(items_con_emb)):
                    progreso_documentos[document_id]["procesados"] = cantidad_ok + cantidad_err
                    time.sleep(0.01)
            except Exception as e:
                cantidad_err += len(lote)
                progreso_documentos[document_id]["errores"] = cantidad_err
                progreso_documentos[document_id].setdefault("motivo", str(e)[:220])
                print(f"[EMBEDDING] Lote falló: {e}", flush=True)
            restante = max(0, estimado_embed - int(time.time() - inicio))
            progreso_documentos[document_id]["estimado_seg"] = restante + estimado_analisis
            time.sleep(PAUSA_ENTRE_LOTES)
        if cantidad_ok == 0:
            actualizar_estado(document_id, "Error")
            progreso_documentos[document_id]["estado"] = "Error"
            progreso_documentos[document_id].setdefault("motivo", "No se pudo indexar el documento.")
            return
        print(f"[BG] Embeddings listos ({cantidad_ok}). Iniciando análisis...", flush=True)
        actualizar_estado(document_id, "Analizando")
        progreso_documentos[document_id].update({
            "fase": "analisis", "total": len(TODOS_LOS_AGENTES),
            "procesados": 0, "estado": "Analizando", "estimado_seg": estimado_analisis,
        })
        inicio_analisis = time.time()
        def on_progreso(completados, total):
            progreso_documentos[document_id]["procesados"] = completados
            restante = max(0, estimado_analisis - int(time.time() - inicio_analisis))
            progreso_documentos[document_id]["estimado_seg"] = restante
        completados, total_agentes = ejecutar_analisis_completo(document_id, on_progreso=on_progreso)
        if completados < total_agentes:
            print(f"[BG] Análisis incompleto: {completados}/{total_agentes} agentes", flush=True)
        estado_final = "Listo" if (cantidad_err == 0 and completados >= total_agentes) else "Listo con errores"
        actualizar_estado(document_id, estado_final)
        progreso_documentos[document_id].update({"fase": "listo", "estado": estado_final, "estimado_seg": 0})
        print(f"[BG] Documento {document_id} listo", flush=True)
    except Exception as e:
        print(f"[BG] Error: {e}", flush=True)
        traceback.print_exc()
        actualizar_estado(document_id, "Error")
        progreso_documentos[document_id]["estado"] = "Error"
        if isinstance(e, extraccion.FormatoNoSoportado):
            progreso_documentos[document_id]["motivo"] = str(e)
    finally:
        if os.path.exists(ruta_temporal):
            try: os.remove(ruta_temporal)
            except Exception: pass


@app.get("/")
def inicio():
    return {"mensaje": "Backend Directa funcionando correctamente", "version": "v2-pdf"}


@app.get("/api/agentes")
def api_agentes():
    return {"agentes": listar_agentes(), "soporte": listar_agentes_soporte(),
            "niveles_guia": getattr(_agentes_mod, "NIVELES_GUIA", {})}


@app.get("/api/estado")
def api_estado():
    """Configuración visible del servidor (sin llaves): versión, verificador y aprendizaje."""
    try:
        import aprendizaje
        persistencia = aprendizaje.estado_tablas(lambda: supabase)
    except Exception as e:
        persistencia = {"error": str(e)}
    try:
        ia = _ia_mod.estado_keys()
    except Exception:
        ia = {}
    proveedores = {
        "gemini": bool(os.getenv("GEMINI_API_KEY")),
        "groq": bool(os.getenv("GROQ_API_KEY") or os.getenv("GROQ_API_KEY_1")),
        "nvidia": bool(os.getenv("NVIDIA_API_KEY")),
    }
    return {"ok": True, "version": app.version, "proveedores": proveedores,
            "verificador": {"chat": verificador.VERIFICAR_CHAT, "analisis": verificador.VERIFICAR_ANALISIS,
                            "subagentes": verificador.MODO_SUBAGENTES, "modelo_escritor": ia.get("llm_primary"),
                            "modelo_verificador": ia.get("verificador")},
            "persistencia": persistencia}


@app.get("/api/progreso/{document_id}")
def consultar_progreso(document_id: str):
    if document_id not in progreso_documentos:
        return {"estado": "No encontrado", "total": 0, "procesados": 0, "fase": "desconocida"}
    return progreso_documentos[document_id]


@app.get("/api/diagnosticos/{document_id}")
def consultar_diagnosticos(document_id: str):
    """Devuelve el estado individual de cada agente y la causa disponible si quedó incompleto."""
    guardados = _leer_diagnosticos(document_id)
    resultados = _obtener_todos_los_analisis(document_id)
    progreso = progreso_documentos.get(document_id, {})
    filas = []
    for key in TODOS_LOS_AGENTES:
        registro = dict(guardados.get(key) or {})
        if _analisis_valido(resultados.get(key)):
            registro.update({"agente": key, "estado": "listo", "codigo_error": None,
                             "mensaje": None, "reintentable": False})
        elif not registro:
            procesando = progreso.get("fase") in ("iniciando", "embeddings", "analisis")
            registro = {"agente": key,
                        "estado": "pendiente" if procesando else "sin_detalle",
                        "codigo_error": None if procesando else "DIAGNOSTICO_NO_DISPONIBLE",
                        "mensaje": None if procesando else "No hay un motivo guardado para esta ejecución anterior. Puedes reintentar el análisis.",
                        "intentos": 0, "reintentable": not procesando}
        filas.append(registro)
    return {"ok": True, "document_id": document_id, "agentes": filas,
            "total": len(filas), "procesados": sum(1 for x in filas if x.get("estado") == "listo"),
            "fase": progreso.get("fase", "desconocida"), "estado_documento": progreso.get("estado")}


def _reintentar_analisis_bg(document_id):
    inicio = time.time()
    estimado = len(GRUPOS_ANALISIS) * (SEGUNDOS_POR_GRUPO + PAUSA_ENTRE_GRUPOS)
    progreso_documentos[document_id] = {"fase": "analisis", "total": len(TODOS_LOS_AGENTES),
                                         "procesados": len(_obtener_todos_los_analisis(document_id)),
                                         "errores": 0, "estado": "Analizando", "estimado_seg": estimado}
    try:
        actualizar_estado(document_id, "Analizando")
        def on_progreso(completados, total):
            progreso_documentos[document_id]["procesados"] = completados
            progreso_documentos[document_id]["estimado_seg"] = max(0, estimado - int(time.time() - inicio))
        completados, total = ejecutar_analisis_completo(document_id, on_progreso=on_progreso, solo_reintentables=True)
        estado = "Listo" if completados >= total else "Listo con errores"
        actualizar_estado(document_id, estado)
        progreso_documentos[document_id].update({"fase": "listo", "estado": estado, "estimado_seg": 0})
    except Exception as e:
        print(f"[REINTENTO] Error: {e}", flush=True)
        codigo, mensaje, _ = _clasificar_error_agente(e)
        faltantes = [k for k in TODOS_LOS_AGENTES if not _analisis_valido(_obtener_analisis_guardado(document_id, k))]
        _actualizar_diagnosticos(document_id, [{"document_id": document_id, "agente": k,
            "estado": "error", "codigo_error": codigo, "mensaje": mensaje, "reintentable": True} for k in faltantes])
        actualizar_estado(document_id, "Listo con errores")
        progreso_documentos[document_id].update({"fase": "listo", "estado": "Listo con errores", "estimado_seg": 0})


@app.post("/api/analisis-reintentar/{document_id}")
def reintentar_analisis_documento(document_id: str):
    actual = progreso_documentos.get(document_id, {})
    if actual.get("fase") in ("iniciando", "embeddings", "analisis"):
        return {"ok": False, "codigo": "ANALISIS_EN_CURSO", "error": "El análisis de este documento ya está en curso."}
    if not _contar_chunks_doc(document_id):
        return {"ok": False, "codigo": "SIN_FRAGMENTOS", "error": "No hay fragmentos indexados para reintentar. Vuelve a subir el documento."}
    progreso_documentos[document_id] = {"fase": "analisis", "total": len(TODOS_LOS_AGENTES),
                                         "procesados": len(_obtener_todos_los_analisis(document_id)),
                                         "errores": 0, "estado": "Analizando", "estimado_seg": 0}
    hilo = threading.Thread(target=_reintentar_analisis_bg, args=(document_id,), daemon=True)
    hilo.start()
    return {"ok": True, "mensaje": "Se inició el reintento de los agentes sin resultado."}


_CACHE_CHUNKS = {}


@app.get("/api/documentos/{document_id}/vista-previa")
def vista_previa_documento(document_id: str, offset: int = 0, limit: int = 12):
    """Entrega fragmentos indexados para leer el contenido del documento en la app."""
    try:
        offset = max(0, offset)
        limit = min(30, max(1, limit))
        documento_resp = (supabase.table("documentos")
                          .select("id, titulo, nombre_archivo, total_paginas, estado, creado_en")
                          .eq("id", document_id).limit(1).execute())
        documentos = documento_resp.data or []
        if not documentos:
            return {"ok": False, "error": "Documento no encontrado", "fragmentos": [], "total_fragmentos": 0}
        fragmentos_resp = (supabase.table("document_chunks")
                           .select("page_number, content")
                           .eq("document_id", document_id)
                           .order("page_number")
                           .range(offset, offset + limit - 1).execute())
        conteo_resp = (supabase.table("document_chunks")
                       .select("id", count="exact")
                       .eq("document_id", document_id).limit(1).execute())
        return {
            "ok": True,
            "documento": documentos[0],
            "fragmentos": fragmentos_resp.data or [],
            "total_fragmentos": conteo_resp.count or 0,
            "offset": offset,
            "limit": limit,
        }
    except Exception as e:
        print("[VISTA_PREVIA] Error:", e, flush=True)
        return {"ok": False, "error": str(e), "fragmentos": [], "total_fragmentos": 0}


@app.get("/api/documentos")
def listar_documentos():
    try:
        resp = (supabase.table("documentos")
                .select("id, titulo, nombre_archivo, total_paginas, estado, creado_en")
                .order("creado_en", desc=True).execute())
        documentos = resp.data or []
        conteo_an = {}
        try:
            for fila in (supabase.table("analisis").select("document_id").execute().data or []):
                conteo_an[fila["document_id"]] = conteo_an.get(fila["document_id"], 0) + 1
        except Exception:
            pass
        ahora = time.time()
        for doc in documentos:
            doc["analisis_count"] = conteo_an.get(doc["id"], 0)
            hit = _CACHE_CHUNKS.get(doc["id"])
            if hit and ahora - hit[0] < 60:
                doc["chunks"] = hit[1]
                continue
            try:
                cnt = supabase.table("document_chunks").select("id", count="exact").eq("document_id", doc["id"]).limit(1).execute()
                doc["chunks"] = cnt.count or 0
                _CACHE_CHUNKS[doc["id"]] = (ahora, doc["chunks"])
            except Exception:
                doc["chunks"] = 0
        return {"ok": True, "documentos": documentos}
    except Exception as e:
        print("[DOCUMENTOS] Error:", e, flush=True)
        return {"ok": False, "error": str(e), "documentos": []}


@app.get("/api/diagnostico/{document_id}")
def diagnostico(document_id: str):
    try:
        doc = supabase.table("documentos").select("*").eq("id", document_id).execute()
        chunks = supabase.table("document_chunks").select("content, page_number").eq("document_id", document_id).limit(10).execute()
        total_chunks = supabase.table("document_chunks").select("id", count="exact").eq("document_id", document_id).execute()
        analisis = supabase.table("analisis").select("agente, score, resultado").eq("document_id", document_id).execute()
        return {
            "ok": True,
            "documento": doc.data[0] if doc.data else None,
            "total_chunks": total_chunks.count,
            "primeros_chunks": chunks.data or [],
            "analisis": [
                {"agente": a["agente"], "score": a["score"],
                 "resumen_len": len((a["resultado"] or {}).get("resumen_ejecutivo", "")),
                 "hallazgos": len((a["resultado"] or {}).get("hallazgos", [])),
                 "senales": len((a["resultado"] or {}).get("senales", [])),
                 "preguntas": len((a["resultado"] or {}).get("preguntas", [])),
                 "recomendaciones": len((a["resultado"] or {}).get("recomendaciones", []))}
                for a in (analisis.data or [])
            ]
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.get("/api/auditoria")
def ver_auditoria(document_id: str = "", limite: int = 50):
    """Registro de accesos a documentos (migracion_v11), solo de la empresa de quien consulta.
    Con `document_id`, solo ese documento (el middleware ya verificó que sea de la empresa)."""
    empresa = seguridad.EMPRESA_ACTUAL.get()
    if not empresa:
        return {"ok": False, "error": "Inicia sesión para usar DIRECTA."}
    try:
        q = (supabase.table("auditoria_accesos")
             .select("accedido_en, usuario_id, document_id, accion, resultado, codigo_http")
             .eq("empresa_rut", empresa))
        if document_id:
            q = q.eq("document_id", document_id)
        filas = q.order("accedido_en", desc=True).limit(max(1, min(int(limite or 50), 200))).execute().data or []
        return {"ok": True, "registros": filas}
    except Exception as e:  # noqa: BLE001
        print(f"[AUDITORIA] No se pudo leer el registro: {e}", flush=True)
        return {"ok": False, "error": "El registro de accesos no está disponible."}


@app.delete("/api/documentos/{document_id}")
def eliminar_documento(document_id: str):
    try:
        import lectura as _lect
        _lect.borrar_original(supabase, document_id)
    except Exception:  # noqa: BLE001
        pass
    try:
        supabase.table("document_chunks").delete().eq("document_id", document_id).execute()
        supabase.table("analisis").delete().eq("document_id", document_id).execute()
        try:
            supabase.table("analisis_diagnosticos").delete().eq("document_id", document_id).execute()
        except Exception:
            pass  # La tabla se agrega con la migración v4; borrar documentos sigue funcionando antes de ejecutarla.
        supabase.table("documentos").delete().eq("id", document_id).execute()
        if document_id in progreso_documentos:
            del progreso_documentos[document_id]
        diagnosticos_en_memoria.pop(document_id, None)
        return {"ok": True, "mensaje": "Documento eliminado"}
    except Exception as e:
        print("[ELIMINAR] Error:", e, flush=True)
        return {"ok": False, "error": str(e)}


@app.post("/api/subir-informe/")
async def subir_informe(document_id: str = Form(...), archivo: UploadFile = File(...)):
    id_seguro = re.sub(r"[^A-Za-z0-9_.-]", "_", document_id)[:80]
    nombre_seguro = re.sub(r"[^A-Za-z0-9_.-]", "_", os.path.basename((archivo.filename or "archivo").replace("\\", "/")))[:120]
    ruta_temporal = f"temp_{id_seguro}_{nombre_seguro}"
    try:
        progreso_documentos[document_id] = {
            "fase": "iniciando", "total": 0, "procesados": 0,
            "errores": 0, "estado": "Iniciando", "estimado_seg": 0,
        }
        with open(ruta_temporal, "wb") as buffer:
            shutil.copyfileobj(archivo.file, buffer)
        if (archivo.filename or "").lower().endswith(".pdf"):
            # Copia del PDF original para que el lector muestre las páginas tal cual (en segundo plano).
            import lectura as _lect
            with open(ruta_temporal, "rb") as f_orig:
                datos_orig = f_orig.read()
            threading.Thread(target=_lect.guardar_original, args=(supabase, document_id, datos_orig), daemon=True).start()
        thread = threading.Thread(
            target=_procesar_documento_bg,
            args=(document_id, ruta_temporal, archivo.filename),
            daemon=True,
        )
        thread.start()
        return {"ok": True, "mensaje": "Documento recibido.", "document_id": document_id}
    except Exception as e:
        traceback.print_exc()
        if os.path.exists(ruta_temporal):
            os.remove(ruta_temporal)
        return {"ok": False, "error": str(e)}

def _buscar_chunks_texto(document_id, pregunta, limite):
    """Búsqueda por palabras exactas (cifras, años, siglas, nombres). [] si falta la migración v10."""
    if not _v10_activo("texto") or not (pregunta or "").strip():
        return []
    try:
        rpc = supabase.rpc("buscar_chunks_texto", {
            "p_document_id": document_id, "p_consulta": pregunta[:500], "p_limite": limite,
        }).execute()
        return rpc.data or []
    except Exception as e:  # noqa: BLE001
        _v10_apagar("texto", e)
        return []


def combinar_busquedas(por_significado, por_texto, limite, k=60):
    """Une las dos búsquedas con "reciprocal rank fusion": cada fragmento suma 1/(k + posición) en
    cada lista donde aparece. Lo que ambas encuentran sube; lo que solo una encuentra también entra."""
    puntaje, filas = {}, {}
    for lista in (por_significado or [], por_texto or []):
        for pos, c in enumerate(lista):
            clave = c.get("id") or (c.get("page_number"), (c.get("content") or "")[:200])
            puntaje[clave] = puntaje.get(clave, 0.0) + 1.0 / (k + pos + 1)
            if clave not in filas:
                filas[clave] = dict(c)
    salida = []
    for clave in sorted(puntaje, key=lambda x: -puntaje[x])[:limite]:
        fila = filas[clave]
        fila.pop("rango", None)
        if fila.get("similarity") is None:
            fila["similarity"] = 0.0
        salida.append(fila)
    return salida


def buscar_chunks(document_id, pregunta, match_threshold=0.05, match_count=8):
    """Fragmentos para responder: búsqueda por significado + búsqueda por palabras exactas."""
    emb = generar_embedding_pregunta(pregunta)
    rpc = supabase.rpc("match_document_chunks", {
        "query_embedding": emb, "match_threshold": match_threshold,
        "match_count": match_count, "p_document_id": document_id,
    }).execute()
    por_significado = rpc.data or []
    por_texto = _buscar_chunks_texto(document_id, pregunta, match_count)
    if not por_texto:
        return por_significado
    return combinar_busquedas(por_significado, por_texto, match_count)


def _construir_contexto_analisis_para_chat(analisis, agente_foco=None):
    if not analisis: return ""
    partes = []
    if agente_foco and agente_foco in analisis:
        r = analisis[agente_foco]
        partes.append(f"[{agente_foco.upper()} - FOCO PRINCIPAL]")
        if r.get("resumen_ejecutivo"):
            partes.append(f"Resumen: {r['resumen_ejecutivo']}")
        for h in (r.get("hallazgos") or [])[:5]:
            if isinstance(h, dict):
                partes.append(f"- Hallazgo: {h.get('titulo','')}. {h.get('descripcion','')}")
        for s in (r.get("senales") or [])[:5]:
            if isinstance(s, dict):
                partes.append(f"- Señal ({s.get('severidad','')}): {s.get('titulo','')}. {s.get('descripcion','')}")
    partes.append("\n[RESÚMENES DE OTROS AGENTES]")
    for ag, r in analisis.items():
        if ag == agente_foco: continue
        if isinstance(r, dict) and r.get("resumen_ejecutivo"):
            partes.append(f"[{ag.upper()}] {r['resumen_ejecutivo']}")
    return "\n".join(partes)


def _parsear_historial(historial, max_turnos=4, max_chars=700):
    """Turnos previos del chat (los manda el frontend como JSON). Tolerante: si viene mal, se ignora."""
    if not historial:
        return []
    try:
        datos = json.loads(historial)
    except Exception:
        return []
    out = []
    if isinstance(datos, list):
        for t in datos[-max_turnos:]:
            if isinstance(t, dict):
                p = str(t.get("pregunta") or "").strip()[:max_chars]
                r = str(t.get("respuesta") or "").strip()[:max_chars]
                if p:
                    out.append({"pregunta": p, "respuesta": r})
    return out


def _pregunta_para_busqueda(pregunta, historial_lista):
    """Una repregunta corta ('¿y por qué?') no sirve para buscar fragmentos: se le suma la pregunta anterior."""
    pregunta = re.sub(r"^\s*\[[^\]]{1,30}\]\s*", "", pregunta)
    pregunta = re.sub(r"^\s*Expl[ií]came con las cifras del documento\s*:\s*", "", pregunta, flags=re.I)
    if historial_lista and len(pregunta.split()) <= 6:
        return f"{historial_lista[-1]['pregunta']} {pregunta}"
    return pregunta


def _extra_prompt_chat(agente_key, pregunta, document_id):
    """Contexto adicional del prompt del chat (lecciones aprobadas y ejemplos bien valorados, Frente C).
    Se completa en aprendizaje.py; si el módulo no está, no agrega nada."""
    try:
        import aprendizaje
        return aprendizaje.contexto_para_prompt(lambda: supabase, agente_key, pregunta, document_id)
    except Exception as e:
        print(f"[APRENDIZAJE] Sin contexto adicional: {e}", flush=True)
        return ""


def construir_prompt_chat(config, chunks, pregunta, analisis_previos, agente_foco=None, historial_lista=None, nombre_doc="",
                          agente_key="general", document_id=None, extra=None):
    contexto_chunks = "\n\n".join(f"[Página {c['page_number']}]\n{c['content']}" for c in chunks)
    contexto_analisis = _construir_contexto_analisis_para_chat(analisis_previos, agente_foco)
    prompt_sistema = (
        f"{config['rol_chat']} "
        "Eres un asistente ejecutivo que conversa con el Gerente General. Responde en español, claro y directo. "
        "IMPORTANTE: 'Directa' es la plataforma que usas, NO es la empresa del documento; el nombre de la empresa "
        "y el período salen de los fragmentos. "
        "Empieza SIEMPRE con la respuesta directa en la primera frase, sin preámbulos. "
        "Si preguntan de qué trata el documento o piden un resumen general, empieza con 'El documento trata de…' "
        "(tipo de documento, empresa, período y propósito), sigue con 3 a 5 puntos clave con cifras en viñetas "
        "y cierra con una línea sobre lo más importante para el directorio. "
        "No uses tablas salvo que el usuario las pida. No escribas etiquetas como [ANÁLISIS PREVIOS…] ni "
        "[Fragmentos pág. N]: cita la página al final de la frase como (pág. N). "
        "Usa un máximo de 250 palabras salvo que pidan más detalle. "
        "Si piden cifras, entrega las cifras exactas de los fragmentos (incluidos los cuadros, donde las columnas "
        "vienen separadas por ' | ') con su unidad y el año; compara fila por fila y no te quedes solo con una frase general. "
        "No uses símbolos de cita especiales (【 】 ■) ni escribas 'ANÁLISIS PREVIOS' en la respuesta. "
        "Los datos y las explicaciones salen de los FRAGMENTOS DEL DOCUMENTO; los ANÁLISIS PREVIOS "
        "solo te orientan sobre qué mirar. Son resúmenes automáticos y pueden equivocarse: si un "
        "fragmento muestra una explicación o una cifra que el análisis dice que no existe, manda "
        "el fragmento y aclara que el análisis previo no la consideró. "
        "NO presentes los ANÁLISIS PREVIOS como cita textual del documento; solo pueden ir entre "
        "comillas frases que aparezcan literalmente en los FRAGMENTOS. "
        "Cuando cites una página usa EXACTAMENTE el número de [Página N] del fragmento; no uses el "
        "número de una sección ni de un cuadro como si fuera una página. "
        "Si algo no consta en los fragmentos, dilo en una frase ('En los fragmentos revisados no "
        "aparece…') y, si ayuda, di qué sí consta. NUNCA pidas la página ni preguntes dónde está. "
        "Si el usuario te corrige, acepta sin discutir."
    )
    if agente_key != "general" and not _es_pregunta_general(pregunta):
        prompt_sistema += "\n\n" + getattr(_agentes_mod, "FORMATO_RESPUESTA_GG", "")
    extra = _extra_prompt_chat(agente_key, pregunta, document_id) if extra is None else extra
    if extra:
        prompt_sistema += "\n\n" + extra
    bloque_hist = ""
    if historial_lista:
        bloque_hist = "CONVERSACIÓN PREVIA (para entender repreguntas; los datos salen del documento):\n" + "\n".join(
            f"P: {t['pregunta']}\nR: {t['respuesta']}" for t in historial_lista) + "\n\n"
    prompt_usuario = (
        (f"NOMBRE DEL ARCHIVO: {nombre_doc}\n\n" if nombre_doc else "") +
        f"ANÁLISIS PREVIOS (fuente principal):\n{contexto_analisis}\n\n"
        f"FRAGMENTOS DEL DOCUMENTO (respaldo):\n{contexto_chunks}\n\n"
        f"{bloque_hist}"
        f"Pregunta: {pregunta}\n\nRespuesta:"
    )
    return prompt_sistema, prompt_usuario


_RE_PIDE_PAGINA = re.compile(
    r"[^.!?\n]*(?:¿[^?\n]*)?(?:ind[ií]c(?:a|ame|arme|as|ar)|dime|dec[ií]r(?:me)?|se[ñn]ala|me\s+puedes?\s+(?:decir|indicar)|"
    r"podr[ií]as?\s+(?:decir|indicar))[^?\n]*p[áa]gina[^?\n]*\?", re.IGNORECASE)


def _quitar_pedido_de_pagina(texto):
    """Red de seguridad: el modelo a veces cierra con '¿Me indicas la página?'. Se elimina esa frase."""
    if not texto:
        return texto
    limpio = _RE_PIDE_PAGINA.sub("", texto)
    # Marcas de cita que algunos modelos agregan (【…】, ■ANÁLISIS PREVIOS■): no se ven bien en pantalla ni en el PDF.
    limpio = re.sub(r"[【\[]\s*(?:■\s*)?AN[ÁA]LISIS PREVIOS?[^】\]]{0,60}[】\]]", "", limpio, flags=re.I)
    limpio = re.sub(r"【[^】]{0,200}】", "", limpio)
    limpio = re.sub(r"■\s*AN[ÁA]LISIS PREVIOS?\s*■?", "", limpio, flags=re.I)
    limpio = limpio.replace("■", "").replace("【", "(").replace("】", ")")
    limpio = re.sub(r"\s*\(\s*p[áa]gs?\.?\s*[-‐‑–—?]*\s*\)", "", limpio, flags=re.I)   # "(pág. -)" sin número
    limpio = re.sub(r" +([.,;:])", r"\1", limpio)
    limpio = re.sub(r"[ \t]+\n", "\n", limpio)
    return re.sub(r"\n{3,}", "\n\n", limpio).strip() or texto


_PALABRAS_VACIAS = {
    "cual", "cuales", "como", "cuando", "donde", "quien", "porque", "existe", "existen", "tiene", "tienen",
    "dispone", "disponen", "documento", "informe", "principal", "causa", "plan", "accion", "revertirla",
    "permita", "comparar", "variaciones", "observadas", "sobre", "entre", "desde", "hasta", "segun",
    "resultado", "resultados", "ejercicio", "financiero", "financieros", "compania", "empresa", "importante",
    "relevante", "relevantes", "informacion", "principales",
}


def _terminos_clave(pregunta, maximo=2):
    """Siglas (EBITDA, HLAG, CAPEX…) primero y, si no hay, palabras largas poco comunes."""
    siglas = re.findall(r"\b[A-ZÁÉÍÓÚÑ]{3,}[A-Z0-9]*\b", pregunta or "")
    out = []
    for t in siglas:
        if t.lower() not in out:
            out.append(t.lower())
    if len(out) < maximo:
        for w in re.findall(r"[A-Za-zÁÉÍÓÚÑáéíóúñ]{9,}", pregunta or ""):
            wl = _normalizar_texto(w)
            if wl not in _PALABRAS_VACIAS and wl not in out:
                out.append(wl)
    return out[:maximo]


def ampliar_chunks(document_id, chunks, pregunta, max_total=10):
    """Suma al resultado de la búsqueda por significado (a) fragmentos que nombran el término
    clave de la pregunta (una sigla como EBITDA) y (b) el fragmento que sigue al mejor resultado,
    porque la explicación de una tabla suele estar justo después. Sin llamadas a la IA."""
    try:
        vistos = {c.get("id") for c in chunks if c.get("id") is not None}
        extra = []
        for t in _terminos_clave(pregunta):
            resp = (supabase.table("document_chunks").select("id, content, page_number")
                    .eq("document_id", document_id).ilike("content", f"%{t}%").limit(25).execute())
            cand = [c for c in (resp.data or []) if c.get("id") not in vistos]
            cand.sort(key=lambda c: -(_bonus_chunk(_normalizar_texto(c.get("content") or ""))))
            for c in cand[:1]:
                extra.append(c); vistos.add(c.get("id"))
        if chunks:
            # Texto contiguo al mejor resultado: otro fragmento de la misma página o, si no hay, de la siguiente.
            # (Los id son UUID aleatorios, así que no sirven para saber cuál fragmento viene después.)
            mejores = sorted(chunks, key=lambda c: -(c.get("similarity") or 0))[:2]
            for c in mejores:
                pag = c.get("page_number")
                if pag is None:
                    continue
                resp = (supabase.table("document_chunks").select("id, content, page_number")
                        .eq("document_id", document_id).in_("page_number", [pag, pag + 1]).limit(12).execute())
                vecinos = sorted(resp.data or [], key=lambda n: (n.get("page_number") != pag, n.get("page_number") or 0))
                textos = {(x.get("content") or "")[:200] for x in list(chunks) + extra}
                for n in vecinos:
                    if n.get("id") not in vistos and (n.get("content") or "")[:200] not in textos:
                        extra.append(n); vistos.add(n.get("id"))
                        break
        for c in extra:
            c.setdefault("similarity", 0.0)
        return (list(chunks) + extra)[:max_total]
    except Exception as e:
        print("[CHAT] No se pudo ampliar la búsqueda:", e, flush=True)
        return chunks


_RE_PREGUNTA_GENERAL = re.compile(
    r"(de\s+qu[eé]\s+(trata|se\s+trata|habla|es)|qu[eé]\s+es\s+(este|el)\s+(documento|informe|archivo|reporte)|"
    r"resum(e|en|ir|ime)|resumen\s+general|descr[ií]b(e|eme)\s+(el|este)\s+(documento|informe)|"
    r"de\s+qu[eé]\s+(documento|informe)|qu[eé]\s+contiene|visi[oó]n\s+general|panorama\s+general)", re.IGNORECASE)


def _es_pregunta_general(pregunta):
    return bool(_RE_PREGUNTA_GENERAL.search(pregunta or ""))


def _agregar_inicio_documento(document_id, chunks, pregunta, n=4):
    """Para 'de qué trata el documento' se suman los primeros fragmentos (portada, índice, mensaje inicial)
    y el nombre del archivo; la búsqueda por significado sola suele traer páginas sueltas."""
    if not _es_pregunta_general(pregunta):
        return chunks
    try:
        resp = (supabase.table("document_chunks").select("id, content, page_number")
                .eq("document_id", document_id).order("page_number").limit(n).execute())
        vistos = {c.get("id") for c in chunks if c.get("id") is not None}
        extra = [c for c in (resp.data or []) if c.get("id") not in vistos]
        for c in extra:
            c["similarity"] = 0.0
        return extra + list(chunks)
    except Exception as e:
        print("[CHAT] No se pudo leer el inicio del documento:", e, flush=True)
        return chunks


def _nombre_documento(document_id):
    try:
        r = supabase.table("documentos").select("titulo, nombre_archivo").eq("id", document_id).limit(1).execute()
        d = (r.data or [{}])[0]
        return d.get("titulo") or d.get("nombre_archivo") or ""
    except Exception:
        return ""


def extraer_fuentes(chunks):
    return [{"pagina": c["page_number"], "preview": c["content"][:200] + "...", "similarity": round(c["similarity"], 3)} for c in chunks]


def _preparar_chat(pregunta, document_id, agente, historial, extra=None):
    """Fragmentos, análisis y prompts de una consulta (lo comparten /api/consultar y el streaming).
    `extra`: contexto de aprendizaje a usar en vez del normal (lo usa la prueba de una lección)."""
    config = obtener_agente(agente)
    hist = _parsear_historial(historial)
    chunks = _agregar_inicio_documento(
        document_id, ampliar_chunks(document_id, buscar_chunks(document_id, _pregunta_para_busqueda(pregunta, hist)), pregunta), pregunta)
    chunks = completar_tablas(document_id, chunks)
    analisis = _obtener_todos_los_analisis(document_id)
    agente_foco = agente if agente in analisis else None
    prompts = None
    if chunks or analisis:
        prompts = construir_prompt_chat(config, chunks, pregunta, analisis, agente_foco, hist,
                                        _nombre_documento(document_id) if _es_pregunta_general(pregunta) else "",
                                        agente_key=agente, document_id=document_id, extra=extra)
    return config, chunks, analisis, prompts


def _responder_para_prueba(pregunta, agente, document_id, extra):
    """Para probar una lección: responde con el contexto indicado y revisa la respuesta con la capa 1
    del verificador (sin IA verificadora, para no duplicar el costo)."""
    config, chunks, analisis, prompts = _preparar_chat(pregunta, document_id, agente, "", extra=extra or "")
    if prompts is None:
        return "", None
    texto = _responder_chat(prompts)
    return texto, verificador.verificacion_solo_codigo(texto, chunks)


def _responder_chat(prompts):
    prompt_sistema, prompt_usuario = prompts
    return _quitar_pedido_de_pagina(llamar_llm_chat(prompt_sistema=prompt_sistema, prompt_usuario=prompt_usuario,
                                                    temperatura=0.2, max_tokens=MAX_TOKENS_CHAT))


def _verificar_chat(pregunta, respuesta, chunks, modo="1"):
    """modo: '1' verifica y corrige; 'solo' verifica sin corregir; '0' no verifica."""
    modo = (modo or "1").strip().lower()
    if modo in ("0", "no", "false") or not verificador.VERIFICAR_CHAT or not respuesta:
        return None
    try:
        return verificador.verificar_respuesta(pregunta, respuesta, chunks, corregir=(modo != "solo"),
                                               mismo_modelo_que=_ia_mod.LLM_PRIMARY)
    except Exception as e:
        traceback.print_exc()
        return {"version": 1, "estado": "no_verificable", "etiqueta": verificador.SELLOS["no_verificable"],
                "resumen": "No se pudo verificar la respuesta.", "motivo": str(e)[:300], "afirmaciones": [],
                "capa1": {"cifras": [], "problemas": []}}


@app.post("/api/consultar/")
def consultar(pregunta: str = Form(...), document_id: str = Form(...), agente: str = Form("general"),
              historial: str = Form(""), verificar: str = Form("1")):
    try:
        config, chunks, analisis, prompts = _preparar_chat(pregunta, document_id, agente, historial)
        if prompts is None:
            return {"ok": True, "respuesta": "No encontré información.", "fuentes": [],
                    "agente": config["nombre"], "agente_key": agente}
        respuesta = _responder_chat(prompts)
        out = {"ok": True, "respuesta": respuesta, "fuentes": extraer_fuentes(chunks),
               "agente": config["nombre"], "agente_key": agente}
        v = _verificar_chat(pregunta, respuesta, chunks, verificar)
        if v:
            out["verificacion"] = v
            if v.get("respuesta_corregida"):
                out["respuesta"] = v["respuesta_corregida"]
                out["respuesta_original"] = respuesta
        return out
    except Exception as e:
        print("[CONSULTAR] Error:", e, flush=True)
        return {"ok": False, "error": str(e)}


@app.post("/api/consultar-stream/")
async def consultar_stream(pregunta: str = Form(...), document_id: str = Form(...), agente: str = Form("general"),
                           historial: str = Form(""), verificar: str = Form("1")):
    print(f"[STREAM] Agente: {obtener_agente(agente)['nombre']}", flush=True)
    try:
        config, chunks, analisis, prompts = await run_in_threadpool(_preparar_chat, pregunta, document_id, agente, historial)
    except Exception as e:
        async def err():
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(err(), media_type="text/event-stream")
    if prompts is None:
        async def vacio():
            yield f"data: {json.dumps({'chunk': 'No encontré información.'})}\n\n"
            yield f"data: {json.dumps({'fuentes': [], 'agente': config['nombre']})}\n\n"
            yield "data: [DONE]\n\n"
        return StreamingResponse(vacio(), media_type="text/event-stream")
    fuentes = extraer_fuentes(chunks)

    async def stream_llm():
        try:
            respuesta = await run_in_threadpool(_responder_chat, prompts)
            if respuesta:
                for i in range(0, len(respuesta), 15):
                    yield f"data: {json.dumps({'chunk': respuesta[i:i+15]})}\n\n"
            yield f"data: {json.dumps({'fuentes': fuentes, 'agente': config['nombre']})}\n\n"
            # Verificación diferida: la respuesta ya está en pantalla y el sello llega después.
            if respuesta and verificador.VERIFICAR_CHAT and (verificar or "1").strip().lower() not in ("0", "no", "false"):
                yield f"data: {json.dumps({'verificando': True})}\n\n"
                v = await run_in_threadpool(_verificar_chat, pregunta, respuesta, chunks, verificar)
                if v:
                    yield f"data: {json.dumps({'verificacion': v}, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"
        except Exception as e:
            print("[STREAM] Error:", e, flush=True)
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
            yield "data: [DONE]\n\n"
    return StreamingResponse(stream_llm(), media_type="text/event-stream")


@app.post("/api/verificar/")
def verificar_texto(document_id: str = Form(...), pregunta: str = Form(""), respuesta: str = Form(...),
                    corregir: str = Form("0")):
    """Verifica una respuesta ya escrita (por ejemplo, una del historial que no tiene sello).
    Recupera los fragmentos con la misma búsqueda del chat."""
    try:
        base = pregunta or respuesta[:300]
        chunks = completar_tablas(document_id, ampliar_chunks(document_id, buscar_chunks(document_id, base), base))
        v = verificador.verificar_respuesta(pregunta, respuesta, chunks, corregir=corregir == "1",
                                            mismo_modelo_que=_ia_mod.LLM_PRIMARY)
        return {"ok": True, "verificacion": v}
    except Exception as e:
        print("[VERIFICAR] Error:", e, flush=True)
        return {"ok": False, "error": str(e)}


jobs_verificacion = {}


@app.post("/api/verificar-analisis/{document_id}")
def verificar_analisis_iniciar(document_id: str):
    """Pasa por el verificador las señales altas y críticas de un análisis ya guardado (documentos
    analizados antes de que existiera el verificador). Corre en segundo plano, ola por ola."""
    for j in jobs_verificacion.values():
        if j["document_id"] == document_id and j["corriendo"]:
            return {"ok": True, "job_id": j["job_id"], "ya_en_curso": True}
    guardados = _obtener_todos_los_analisis(document_id)
    if not guardados:
        return {"ok": False, "error": "El documento no tiene análisis guardados."}
    job_id = str(uuid.uuid4())
    olas = [g for g in GRUPOS_ANALISIS if any(k in guardados for k in g["agentes"])]
    job = {"job_id": job_id, "document_id": document_id, "corriendo": True, "total": len(olas), "procesadas": 0,
           "revisadas": 0, "contradichas": 0, "no_respaldadas": 0, "errores": []}
    jobs_verificacion[job_id] = job

    def worker():
        try:
            for g in olas:
                claves = [k for k in g["agentes"] if k in guardados and _analisis_valido(guardados[k])]
                if claves:
                    chunks = seleccionar_chunks_para_grupo(document_id, claves, max_chars=g.get("contexto_chars"))
                    res = {k: guardados[k] for k in claves}
                    resumen = _verificar_senales_grupo(res, chunks, document_id) or {}
                    if resumen.get("error"):
                        job["errores"].append(f"{g['nombre']}: {resumen['error']}")
                    for k, r in res.items():
                        _guardar_analisis(document_id, k, r)
                    for campo in ("revisadas", "contradichas", "no_respaldadas"):
                        job[campo] += int(resumen.get(campo) or 0)
                job["procesadas"] += 1
        except Exception as e:
            traceback.print_exc()
            job["errores"].append(str(e))
        finally:
            job["corriendo"] = False
    threading.Thread(target=worker, daemon=True).start()
    return {"ok": True, "job_id": job_id, "total": len(olas)}


@app.get("/api/verificar-analisis-estado/{job_id}")
def verificar_analisis_estado(job_id: str):
    job = jobs_verificacion.get(job_id)
    if not job:
        return {"ok": False, "error": "Verificación no encontrada"}
    return {"ok": True, **job}


# ============================================================================
# FRENTE A · RUTA DE PREGUNTAS GUÍA Y "PREPARAR MI REUNIÓN"
# ============================================================================
_CACHE_CORPUS = {}
_PESO_SEV = {"crítica": 3, "alta": 2, "media": 1, "baja": 0}


def _corpus_documento(document_id, ttl=600):
    """Texto completo del documento normalizado (para saber si trata un tema). Se guarda 10 minutos."""
    hit = _CACHE_CORPUS.get(document_id)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        texto = " ".join(_normalizar_texto(c.get("content") or "") for c in _cargar_chunks_documento(document_id))
    except Exception as e:
        print(f"[RUTA] No se pudo leer el documento: {e}", flush=True)
        texto = ""
    _CACHE_CORPUS[document_id] = (time.time(), texto)
    return texto


def _menciona(texto_norm, temas):
    return [t for t in temas if _patron_keyword(t).search(texto_norm)]


def ruta_preguntas(document_id, agente_key):
    """Las 6 preguntas guía del agente, en orden. Las que abordan una señal alta o crítica del análisis suben
    al primer lugar; las que el documento no permite contestar se marcan para poder saltarlas."""
    config = obtener_agente(agente_key)
    guia = config.get("preguntas_guia") or []
    if not guia:
        return []
    analisis = _obtener_todos_los_analisis(document_id).get(agente_key) or {}
    senales = [x for x in (analisis.get("senales") or []) if isinstance(x, dict)]
    corpus = _corpus_documento(document_id)
    salida = []
    for q in guia:
        mejor = None
        for sg in senales:
            sev = _norm_sev(sg.get("severidad"))
            if _PESO_SEV[sev] < 2:
                continue
            texto = _normalizar_texto(f"{sg.get('titulo', '')} {sg.get('descripcion', '')}")
            if _menciona(texto, q["temas"]) and (mejor is None or _PESO_SEV[sev] > _PESO_SEV[mejor[0]]):
                mejor = (sev, sg.get("titulo", ""))
        hay_tema = bool(_menciona(corpus, q["temas"])) if corpus else True
        salida.append({
            "id": q["id"], "orden_original": q["orden"], "nivel": q["nivel"], "pregunta": q["pregunta"],
            "prioridad": _PESO_SEV[mejor[0]] if mejor else 0,
            "motivo": f"Sube porque el agente detectó una señal {mejor[0]}: {mejor[1]}" if mejor else "",
            "puede_saltarse": not hay_tema,
            "motivo_salto": "" if hay_tema else "El documento no parece tratar este tema; puedes saltarla.",
        })
    salida.sort(key=lambda x: (-x["prioridad"], x["orden_original"]))
    return salida


@app.get("/api/ruta-preguntas/{document_id}/{agente}")
def api_ruta_preguntas(document_id: str, agente: str):
    try:
        return {"ok": True, "agente": agente, "preguntas": ruta_preguntas(document_id, agente),
                "niveles": getattr(_agentes_mod, "NIVELES_GUIA", {})}
    except Exception as e:
        print("[RUTA] Error:", e, flush=True)
        return {"ok": False, "error": str(e), "preguntas": []}


_CACHE_PREPARACION = {}   # {document_id: {item_id: respuesta sugerida}}
MARCA_PREPARAR = "[PREPARAR REUNION DIRECTA]"


_PALABRAS_VACIAS_PREP = {"para", "como", "esta", "este", "estos", "estas", "sobre", "entre", "desde", "hasta", "cual",
                         "cuales", "cuanto", "donde", "porque", "tiene", "tienen", "hacer", "puede", "sera", "debe",
                         "deben", "empresa", "compania", "sociedad", "directorio", "gerente", "general", "plan",
                         "nuestro", "nuestra", "frente", "respecto", "medidas"}


def _palabras_clave(texto):
    return {w for w in re.findall(r"[a-z0-9]{4,}", _normalizar_texto(texto or "")) if w not in _PALABRAS_VACIAS_PREP}


def _senal_relacionada(pregunta, senales):
    """La señal del agente de la que trata la pregunta (al menos 2 palabras clave en común), o None."""
    clave = _palabras_clave(pregunta)
    mejor, puntaje = None, 1
    for sg in senales:
        comunes = len(clave & _palabras_clave(f"{sg.get('titulo', '')} {sg.get('descripcion', '')}"))
        if comunes > puntaje:
            mejor, puntaje = sg, comunes
    return mejor


def _items_preparacion(document_id, max_items=12):
    from modulos_base import id_estable
    analisis = _obtener_todos_los_analisis(document_id)
    filas = []
    for ag, r in analisis.items():
        if not _analisis_valido(r):
            continue
        senales = sorted([x for x in (r.get("senales") or []) if isinstance(x, dict)],
                         key=lambda x: _ORDEN_SEV[_norm_sev(x.get("severidad"))])
        peor = senales[0] if senales else None
        for q in (r.get("preguntas") or []):
            texto = str((q.get("pregunta") if isinstance(q, dict) else q) or "").strip()
            if not texto:
                continue
            # La severidad es la de la señal de la que trata la pregunta; si no trata de ninguna, la del
            # riesgo más alto del área (y se marca así, para no presentarla como si fuera de la pregunta).
            relacionada = _senal_relacionada(texto, senales)
            base = relacionada or peor or {}
            filas.append((ag, {
                "id": id_estable(document_id, ag, texto), "agente": ag, "pregunta": texto,
                "severidad": _norm_sev(base.get("severidad")) if base else "baja",
                "motivo": base.get("titulo", ""),
                "relacion": "pregunta" if relacionada else "area",
                "verificacion_motivo": (base.get("verificacion") or {}).get("estado"),
            }))
    filas.sort(key=lambda f: (_ORDEN_SEV[f[1]["severidad"]], _es_integrador(f[0])))
    elegidas = [it for _, it in _repartir(filas, max_items, max_por_agente=2)]
    elegidas.sort(key=lambda it: _ORDEN_SEV[it["severidad"]])
    cache = _CACHE_PREPARACION.get(document_id, {})
    for it in elegidas:
        if it["id"] in cache:
            it["sugerida"] = cache[it["id"]]
    senales_clave = []
    for ag, r in analisis.items():
        for sg in (r.get("senales") or []):
            if isinstance(sg, dict) and _norm_sev(sg.get("severidad")) in ("crítica", "alta"):
                senales_clave.append({"agente": ag, "titulo": sg.get("titulo", ""), "descripcion": sg.get("descripcion", ""),
                                      "severidad": _norm_sev(sg.get("severidad")), "verificacion": sg.get("verificacion")})
    senales_clave.sort(key=lambda x: (_ORDEN_SEV[x["severidad"]], _es_integrador(x["agente"])))
    return elegidas, senales_clave[:6]


@app.get("/api/preparar-reunion/{document_id}")
def api_preparar_reunion(document_id: str):
    try:
        items, senales = _items_preparacion(document_id)
        return {"ok": True, "preguntas": items, "senales_clave": senales,
                "nombre_documento": _nombre_documento(document_id)}
    except Exception as e:
        print("[PREPARAR] Error:", e, flush=True)
        return {"ok": False, "error": str(e), "preguntas": [], "senales_clave": []}


_PROMPT_PREPARAR = (
    f"{MARCA_PREPARAR}\nEres el asesor que prepara al Gerente General para la sesión de directorio. Para cada "
    "pregunta que el directorio probablemente le hará, redacta la respuesta que el gerente puede dar (máximo 90 "
    "palabras, en primera persona del plural), usando SOLO los fragmentos de esa pregunta y citando la página "
    "como (pág. N). Si los fragmentos no permiten responder, dilo y escribe en 'falta' qué dato hay que pedir. "
    "No inventes cifras. Cada pregunta tiene una clave corta (P1, P2…): devuélvela EXACTA en 'clave'. "
    "Responde ÚNICAMENTE con este JSON:\n"
    '{"respuestas":[{"clave":"P1","respuesta":"...","falta":"dato que falta o vacío"}]}'
)


def _clave_de_respuesta(x, claves):
    """Acepta 'P1', 'p1', '1', 'PREGUNTA P1' o el id original; devuelve la clave P<n> o None."""
    for campo in ("clave", "id", "pregunta_id"):
        bruto = str(x.get(campo) or "").strip()
        if not bruto:
            continue
        if bruto in claves.values():  # el modelo devolvió el id largo original
            return next(k for k, v in claves.items() if v == bruto)
        m = re.search(r"(?:^|[^0-9a-z])p?\s*(\d{1,2})\s*$", bruto, re.I)
        if m and f"P{int(m.group(1))}" in claves:
            return f"P{int(m.group(1))}"
    return None


def _responder_lote(document_id, lote):
    """Un llamado a la IA para hasta 4 preguntas. Devuelve {id: respuesta sugerida}."""
    claves, bloques, frags_por_id = {}, [], {}
    for n, it in enumerate(lote, 1):
        clave = f"P{n}"
        claves[clave] = it["id"]
        try:
            ch = completar_tablas(document_id, ampliar_chunks(
                document_id, buscar_chunks(document_id, it["pregunta"], match_count=6), it["pregunta"], max_total=7))
        except Exception as e:  # noqa: BLE001
            print(f"[PREPARAR] Sin fragmentos para {clave}: {e}", flush=True)
            ch = []
        frags_por_id[it["id"]] = ch
        contexto = "\n".join(f"[Página {c.get('page_number') or '?'}] "
                             f"{(c.get('content') or '')[:MAX_CHARS_TABLA_COMPLETA if c.get('tabla_completa') else 3200]}"
                             for c in ch)
        bloques.append(f"### {clave} ({_nombre_corto_agente(it['agente'])})\n{it['pregunta']}\n"
                       f"FRAGMENTOS:\n{contexto or '(sin fragmentos)'}")
    try:
        texto = llamar_llm_chat(_PROMPT_PREPARAR, "\n\n".join(bloques) + "\n\nDevuelve el JSON.", temperatura=0.2,
                                max_tokens=2000, json_mode=True)
        data = parsear_json_respuesta(texto)
    except Exception as e:  # noqa: BLE001
        print(f"[PREPARAR] Lote sin respuesta: {e}", flush=True)
        data = {}
    lista = data.get("respuestas") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    lista = [x for x in (lista or []) if isinstance(x, dict)]
    resultados = {}
    for pos, x in enumerate(lista):
        clave = _clave_de_respuesta(x, claves)
        if clave is None and len(lista) == len(lote):
            clave = f"P{pos + 1}"  # sin clave reconocible, pero en el mismo orden y cantidad
        if clave is None or claves[clave] in resultados:
            continue
        item_id = claves[clave]
        resp = _quitar_pedido_de_pagina(str(x.get("respuesta") or "").strip())
        if not resp:
            continue
        v = verificador.verificacion_solo_codigo(resp, frags_por_id[item_id])
        resultados[item_id] = {"respuesta": resp, "falta": str(x.get("falta") or "").strip(),
                               "verificacion": {k: v[k] for k in ("estado", "etiqueta", "resumen")},
                               "alertas": [p["detalle"] for p in v["capa1"]["problemas"] if p["gravedad"] != "baja"][:3],
                               "fecha": datetime.now().isoformat(timespec="seconds")}
    if len(resultados) < len(lote):
        print(f"[PREPARAR] {len(lote) - len(resultados)} de {len(lote)} preguntas sin respuesta en el lote", flush=True)
    return resultados


def _sugerir_respuestas(document_id, items):
    """Respuestas sugeridas para el GG, en lotes de 4 preguntas por llamada (en paralelo), solo con fragmentos
    del documento. Las que falten se reintentan una vez. Cada una pasa por la capa 1 del verificador."""
    from concurrent.futures import ThreadPoolExecutor
    lotes = [items[i:i + 4] for i in range(0, len(items), 4)]
    resultados = {}
    if lotes:
        with ThreadPoolExecutor(max_workers=min(3, len(lotes))) as ex:
            for r in ex.map(lambda lote: _responder_lote(document_id, lote), lotes):
                resultados.update(r)
    faltan = [it for it in items if it["id"] not in resultados]
    if faltan:
        print(f"[PREPARAR] Reintentando {len(faltan)} preguntas sin respuesta", flush=True)
        for i in range(0, len(faltan), 4):
            resultados.update(_responder_lote(document_id, faltan[i:i + 4]))
    return resultados


@app.post("/api/preparar-reunion/{document_id}/respuestas")
def api_preparar_respuestas(document_id: str, payload: dict = Body(default={})):
    try:
        items, _ = _items_preparacion(document_id)
        ids = set((payload or {}).get("ids") or [])
        objetivo = [it for it in items if (it["id"] in ids if ids else "sugerida" not in it)][:8]
        if not objetivo:
            return {"ok": True, "preguntas": items, "generadas": 0}
        nuevas = _sugerir_respuestas(document_id, objetivo)
        _CACHE_PREPARACION.setdefault(document_id, {}).update(nuevas)
        for it in items:
            if it["id"] in nuevas:
                it["sugerida"] = nuevas[it["id"]]
        return {"ok": True, "preguntas": items, "generadas": len(nuevas)}
    except Exception as e:
        traceback.print_exc()
        return {"ok": False, "error": str(e)}


@app.post("/api/preparar-reunion/{document_id}/pdf")
def api_preparar_reunion_pdf(document_id: str, payload: str = Form(...)):
    """Genera un PDF breve con las respuestas que ya fueron sugeridas y revisadas en la app."""
    try:
        data = json.loads(payload)
        items = data.get("items", [])
        if not isinstance(items, list) or not items:
            return HTMLResponse(content="No hay respuestas sugeridas para exportar", status_code=400)

        nombre_doc = _esc_html(_nombre_documento(document_id) or "Documento")
        fecha = datetime.now().strftime("%d/%m/%Y")
        from modulos_base import CSS_PDF, CLASIFICACION

        tarjetas = []
        for numero, it in enumerate(items[:50], 1):
            pregunta = _esc_html(str(it.get("pregunta") or ""))
            respuesta = _render_markdown_a_html(str(it.get("respuesta") or ""))
            agente = _esc_html(str(it.get("agente") or "Asistente"))
            verif = it.get("verificacion") if isinstance(it.get("verificacion"), dict) else {}
            estado = str(verif.get("estado") or "")
            color = "#2F6B4F" if estado in ("cifras_ok", "verificada") else "#A67C00"
            etiqueta = _esc_html(str(verif.get("etiqueta") or "Verificación pendiente"))
            resumen = _esc_html(str(verif.get("resumen") or "Confirma la respuesta directamente en el documento antes de utilizarla."))
            falta = _esc_html(str(it.get("falta") or ""))
            alertas = "".join(f"<li>{_esc_html(str(a))}</li>" for a in (it.get("alertas") or [])[:5])
            pendiente_html = f"<div class='pendiente'><b>Pendiente:</b> {falta}</div>" if falta else ""
            alertas_html = f"<ul>{alertas}</ul>" if alertas else ""
            tarjetas.append(
                f"<table class='pregunta' width='100%' cellpadding='0' cellspacing='0'><tr><td>"
                f"<div class='tema'>{numero:02d} &nbsp; {_esc_html(agente)}</div>"
                f"<div class='preg'>{pregunta}</div>"
                f"<div class='respuesta'>{respuesta}</div>"
                f"<div class='verif' style='color:{color}'><b>{etiqueta}</b> &middot; {resumen}</div>"
                f"{pendiente_html}{alertas_html}"
                f"</td></tr></table>"
            )

        import reporte_editorial as R
        tarj = []
        for it in items[:50]:
            verif = it.get("verificacion") if isinstance(it.get("verificacion"), dict) else {}
            ok = str(verif.get("estado") or "") in ("cifras_ok", "verificada", "respaldada")
            pie = f"{verif.get('etiqueta') or 'Verificación pendiente'} · {verif.get('resumen') or 'Confírmala en el documento antes de usarla.'}"
            if it.get("falta"):
                pie += f"   ·   Pendiente: {it.get('falta')}"
            tarj.append({"color": "#2F6B4F" if ok else "#A67C00", "etiqueta": str(it.get("agente") or "Asistente"),
                         "titulo": str(it.get("pregunta") or ""), "texto": str(it.get("respuesta") or ""), "pie": pie})
        pdf = R.reporte_pdf(
            {"kicker": "Preparar mi reunión", "titulo": "Preguntas y respuestas para el directorio",
             "subtitulo": "Sugerencias basadas en el documento. Revisa las fuentes y los pendientes antes de compartirlas.",
             "documento": _nombre_documento(document_id) or "Documento", "fecha": fecha, "cifra": (str(len(tarj)), "Preguntas preparadas")},
            [("Preguntas y respuestas", f"{len(tarj)} respuestas sugeridas", R.tarjetas(tarj))], "Preparar mi reunión")
        pdf_buffer = io.BytesIO(pdf)
        pdf_buffer.seek(0)
        nombre = f"DIRECTA_Respuestas_Reunion_{datetime.now().strftime('%Y-%m-%d')}.pdf"
        return StreamingResponse(pdf_buffer, media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{nombre}"'})
    except Exception as e:
        print("[PREPARAR PDF] Error:", e, flush=True)
        traceback.print_exc()
        return HTMLResponse(content="Error generando el PDF de respuestas", status_code=500)


# ============================================================================
# SUGERENCIAS
# ============================================================================
def _titulo_corto(item, limite=90):
    t = (item.get("titulo") if isinstance(item, dict) else str(item)) or ""
    t = " ".join(t.split()).strip(" .:")
    return t[:limite].rstrip()


def _sugerencias_de_agente(r, etiqueta=""):
    """Preguntas que el documento SÍ puede contestar: salen de lo que el agente encontró (hallazgos) y de
    sus alertas (para comprobarlas contra el texto). Las 'preguntas probables del directorio' no se usan
    aquí: son huecos del documento, así que el chat no podría responderlas."""
    out = []
    for h in (r.get("hallazgos") or [])[:3]:
        t = _titulo_corto(h)
        if t:
            out.append(f"{etiqueta}Explícame con las cifras del documento: {t}")
    for sn in (r.get("senales") or [])[:2]:
        t = _titulo_corto(sn)
        if t:
            out.append(f"{etiqueta}Comprueba en el documento esta alerta: {t}")
    return out


@app.post("/api/sugerencias/")
async def sugerencias(document_id: str = Form(...), agente: str = Form("general")):
    try:
        analisis = _obtener_todos_los_analisis(document_id)
        if agente in analisis:
            sug = _sugerencias_de_agente(analisis[agente])
            if sug:
                return {"ok": True, "sugerencias": sug[:5], "fuente": "analisis_agente"}
        if agente == "general" and analisis:
            todas = []
            for ag, r in analisis.items():
                if isinstance(r, dict):
                    todas.extend(_sugerencias_de_agente(r, f"[{ag.upper()}] ")[:1])
            if todas:
                return {"ok": True, "sugerencias": todas[:6], "fuente": "analisis_combinado"}
        return {"ok": True, "sugerencias": ["¿De qué trata el documento?", "¿Qué cifras clave aparecen?", "¿Qué riesgos se mencionan?", "¿Qué resultado tuvo el ejercicio?"], "fuente": "fallback"}
    except Exception as e:
        print("[SUGERENCIAS] Error:", e, flush=True)
        return {"ok": False, "error": str(e)}


# ============================================================================
# ANÁLISIS MANUAL
# ============================================================================
@app.post("/api/analizar-iniciar/")
async def analizar_iniciar(document_id: str = Form(...), agentes: str = Form(...)):
    try:
        agentes_list = json.loads(agentes)
        if not isinstance(agentes_list, list) or not agentes_list:
            return {"ok": False, "error": "Lista vacía"}
        agentes_list = [k for k in agentes_list if k in TODOS_LOS_AGENTES]
        if not agentes_list:
            return {"ok": False, "error": "Ningún agente válido en la lista"}
        # Evita pagar dos veces el mismo análisis (doble clic, otra pestaña, documento aún procesándose)
        if progreso_documentos.get(document_id, {}).get("fase") in ("iniciando", "embeddings", "analisis"):
            return {"ok": False, "error": "El documento todavía se está procesando."}
        for j in jobs_analisis.values():
            if j["document_id"] == document_id and j.get("corriendo"):
                return {"ok": False, "error": "Ya hay un análisis en curso para este documento.", "job_id": j["job_id"]}
        job_id = str(uuid.uuid4())
        n_grupos = sum(1 for g in GRUPOS_ANALISIS if any(k in agentes_list for k in g["agentes"]))
        estimado_seg = n_grupos * (SEGUNDOS_POR_GRUPO + PAUSA_ENTRE_GRUPOS)
        jobs_analisis[job_id] = {
            "job_id": job_id, "document_id": document_id, "agentes": agentes_list,
            "resultados": {}, "corriendo": True, "detenido": False, "pausado": False,
            "iniciado_en": datetime.now().isoformat(), "estimado_seg": estimado_seg,
            "inicio_ts": time.time(), "errores": [],
        }
        def worker():
            job = jobs_analisis[job_id]
            memoria = {}
            try:
                for i, grupo in enumerate(GRUPOS_ANALISIS):
                    if job.get("detenido"): break
                    while job.get("pausado") and not job.get("detenido"):
                        time.sleep(1)
                    if job.get("detenido"): break
                    pendientes = [k for k in grupo["agentes"] if k in agentes_list]
                    if not pendientes: continue
                    a_analizar = []
                    for key in pendientes:
                        # Nunca se repite un análisis ya guardado (ahorra IA)
                        existente = _obtener_analisis_guardado(document_id, key)
                        if _analisis_valido(existente):
                            job["resultados"][key] = existente
                            memoria[key] = existente
                        else:
                            a_analizar.append(key)
                    if not a_analizar: continue
                    resumenes = _resumenes_previos_para_grupo(document_id, i, memoria)
                    resultados, error = _analizar_grupo(document_id, a_analizar, resumenes, grupo)
                    for key, r in resultados.items():
                        job["resultados"][key] = r
                        memoria[key] = r
                    if error:
                        job.setdefault("errores", []).append(f"{grupo['nombre']}: {error}")
                    quedan = any(k in agentes_list for g in GRUPOS_ANALISIS[i + 1:] for k in g["agentes"])
                    if quedan and not job.get("detenido"):
                        time.sleep(PAUSA_ENTRE_GRUPOS)
            except Exception as e:
                traceback.print_exc()
                job.setdefault("errores", []).append(str(e))
            finally:
                job["corriendo"] = False
        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True, "job_id": job_id, "estimado_seg": estimado_seg}
    except Exception as e:
        print("[ANALIZAR-INICIAR] Error:", e, flush=True)
        return {"ok": False, "error": str(e)}


@app.get("/api/analizar-estado/{job_id}")
def analizar_estado(job_id: str):
    if job_id not in jobs_analisis:
        return {"ok": False, "error": "Job no encontrado"}
    job = jobs_analisis[job_id]
    restante = 0
    if job["corriendo"] and not job.get("pausado"):
        restante = max(0, int(job.get("estimado_seg", 0) - (time.time() - job.get("inicio_ts", time.time()))))
    return {"ok": True, "job_id": job_id, "corriendo": job["corriendo"], "detenido": job["detenido"],
            "pausado": job.get("pausado", False), "agentes": job["agentes"],
            "resultados": job["resultados"], "completados": len(job["resultados"]),
            "total": len(job["agentes"]), "estimado_restante_seg": restante,
            "errores": job.get("errores", [])}


@app.post("/api/analizar-detener/{job_id}")
def analizar_detener(job_id: str):
    if job_id not in jobs_analisis: return {"ok": False, "error": "Job no encontrado"}
    jobs_analisis[job_id]["detenido"] = True
    return {"ok": True}


@app.post("/api/analizar-pausar/{job_id}")
def analizar_pausar(job_id: str):
    if job_id not in jobs_analisis: return {"ok": False, "error": "Job no encontrado"}
    jobs_analisis[job_id]["pausado"] = True
    return {"ok": True}


@app.post("/api/analizar-reanudar/{job_id}")
def analizar_reanudar(job_id: str):
    if job_id not in jobs_analisis: return {"ok": False, "error": "Job no encontrado"}
    jobs_analisis[job_id]["pausado"] = False
    return {"ok": True}


@app.get("/api/analisis-completos/{document_id}")
def analisis_completos(document_id: str):
    try:
        resp = (supabase.table("analisis").select("agente, resultado, score")
                .eq("document_id", document_id).execute())
        data = resp.data or []
        return {"ok": True, "analisis": {row["agente"]: row["resultado"] for row in data}, "count": len(data)}
    except Exception as e:
        return {"ok": False, "error": str(e), "analisis": {}}


# ============================================================================
# INFORME
# ============================================================================
SEVERIDAD_ORDEN = {"crítica": 0, "critica": 0, "alta": 1, "media": 2, "baja": 3}


def _score_label(s):
    # Con el score por señales, una sola señal alta ya baja de 90: no debe verse como "sin observaciones"
    if s >= 90: return "Sin observaciones", "#2F6B4F"
    if s >= 75: return "Menor atención", "#7cb342"
    if s >= 55: return "Requiere revisión", "#A67C00"
    if s >= 40: return "Observaciones serias", "#C2571A"
    return "Observaciones críticas", "#8E1B2E"


def _severidad_color(sev):
    sev = (sev or "").lower()
    if "crít" in sev or "crit" in sev: return "#8E1B2E"
    if "alt" in sev: return "#C2571A"
    if "med" in sev: return "#A67C00"
    if "baj" in sev: return "#2F6B4F"
    return "#888"


def _es_integrador(key):
    try:
        return obtener_agente(key).get("tipo") == "integrador"
    except Exception:
        return False


def _repartir(items, max_total, max_por_agente=None):
    """Reparte la selección entre agentes (round-robin) para que uno solo no cope la lista.
    `items`: lista de (agente, valor) ya ordenada por prioridad. Mantiene el orden relativo."""
    por_agente, orden = {}, []
    for ag, v in items:
        if ag not in por_agente:
            por_agente[ag] = []
            orden.append(ag)
        por_agente[ag].append(v)
    out, ronda = [], 0
    while len(out) < max_total:
        avanzo = False
        for ag in orden:
            if max_por_agente is not None and ronda >= max_por_agente:
                continue
            if ronda < len(por_agente[ag]):
                out.append((ag, por_agente[ag][ronda]))
                avanzo = True
                if len(out) >= max_total:
                    break
        if not avanzo:
            break
        ronda += 1
    return out


def _nombre_corto_agente(key):
    try:
        nombre = obtener_agente(key).get("nombre", key)
    except Exception:
        nombre = key
    nombre = re.sub(r"^Agente\s+", "", nombre)
    nombre = re.sub(r"\s*\(.*?\)\s*$", "", nombre)
    return nombre or key


def _construir_resumen_general(items):
    analisis_por_agente = {}
    for it in items:
        if it.get("tipo") == "analisis":
            key = it.get("agente_key", "general")
            r = it.get("resultado", {})
            if isinstance(r, dict):
                analisis_por_agente[key] = r
    if not analisis_por_agente:
        return "No hay análisis disponibles."
    con_info = []
    for key, r in analisis_por_agente.items():
        if len(r.get("hallazgos", [])) > 0 or len(r.get("senales", [])) > 0:
            con_info.append(key)
    total = len(analisis_por_agente)
    n_con = len(con_info)
    partes = []
    if n_con <= 2:
        if n_con == 0:
            frase = f"Ninguno de los {total} agentes especializados identificó contenido sustantivo en el documento."
        elif n_con == 1:
            frase = f"Solo 1 de los {total} agentes especializados identificó contenido relevante para su área."
        else:
            frase = f"Solo {n_con} de los {total} agentes especializados identificaron contenido relevante."
        partes.append(frase + " El documento no contiene la información necesaria para una preparación integral de sesión de directorio.")
        return "\n\n".join(partes)
    if n_con == 1:
        frase = f"El documento fue evaluado por {total} agentes especializados. 1 de ellos identificó hallazgos relevantes para su área."
    else:
        frase = f"El documento fue evaluado por {total} agentes especializados. {n_con} de ellos identificaron hallazgos relevantes."
    partes.append(frase)

    # Datos reales del análisis: conteo por severidad, señales más graves y áreas con menor puntaje.
    conteo = {"crítica": 0, "alta": 0, "media": 0, "baja": 0}
    graves = []
    n_transversales = 0
    for key in con_info:
        for s in (analisis_por_agente[key].get("senales") or []):
            if not isinstance(s, dict):
                continue
            sev = _norm_sev(s.get("severidad"))
            conteo[sev] += 1
            if _es_integrador(key):
                n_transversales += 1
            if sev in ("crítica", "alta") and str(s.get("titulo") or "").strip():
                graves.append((_ORDEN_SEV[sev], key, str(s["titulo"]).strip(), sev))
    n_senales = sum(conteo.values())
    if n_senales:
        plural = {"crítica": "críticas", "alta": "altas", "media": "medias", "baja": "bajas"}
        detalle = ", ".join(f"{conteo[k]} {plural[k]}" for k in ("crítica", "alta", "media", "baja") if conteo[k])
        extra = (f" {n_transversales} de ellas son transversales (Riesgos y Estrategia cruzan hechos que otros "
                 "agentes ya reportaron, por lo que pueden repetir un mismo tema).") if n_transversales else ""
        partes.append(f"En total se levantaron {n_senales} señales: {detalle}.{extra}")
    # Primero las de los agentes especialistas; las transversales (que repiten temas) después, a igual severidad
    graves.sort(key=lambda g: (g[0], _es_integrador(g[1])))
    if graves:
        partes.append("Señales de mayor severidad: " + "; ".join(
            f"{_nombre_corto_agente(k)}: {t} ({sev})" for _, k, t, sev in graves[:5]) + ".")
    con_score = []
    for key in con_info:
        try:
            con_score.append((int(analisis_por_agente[key].get("score", 0)), key))
        except (TypeError, ValueError):
            pass
    bajos = [(sc, k) for sc, k in sorted(con_score) if sc < 70][:3]
    if bajos:
        partes.append("Áreas que requieren más atención según su puntaje: " + ", ".join(
            f"{_nombre_corto_agente(k)} ({sc}/100)" for sc, k in bajos) + ".")
    partes.append("A continuación se presenta la síntesis de los aspectos más importantes.")
    return "\n\n".join(partes)


@app.post("/api/informe/")
async def generar_informe(document_id: str = Form(...), payload: str = Form(...)):
    try:
        data = json.loads(payload)
        items = data.get("items", [])
        doc_info = data.get("documento", {})
        por_agente = {}
        for it in items:
            key = it.get("agente_key") or it.get("agente") or "general"
            nombre = it.get("agente") or "Asistente General"
            if key not in por_agente:
                por_agente[key] = {"nombre": nombre, "chats": [], "analisis": []}
            if it.get("tipo") == "chat":
                por_agente[key]["chats"].append(it)
            elif it.get("tipo") == "analisis":
                por_agente[key]["analisis"].append(it)
        resumen_general = _construir_resumen_general(items)
        pdf_buffer = io.BytesIO(_pdf_informe(doc_info, resumen_general, por_agente))
        pdf_buffer.seek(0)
        nombre_pdf = f"Directa_Informe_{datetime.now().strftime('%Y-%m-%d')}.pdf"
        return StreamingResponse(pdf_buffer, media_type="application/pdf",
                                 headers={"Content-Disposition": f'attachment; filename="{nombre_pdf}"'})
    except Exception as e:
        print("[INFORME] Error:", e, flush=True)
        traceback.print_exc()
        return HTMLResponse(content=f"<h1>Error</h1><pre>{traceback.format_exc()}</pre>", status_code=500)


def _pdf_informe(doc_info, resumen_general, por_agente):
    """Informe para el directorio con el estilo de la Memoria (portada, secciones, tarjetas)."""
    import reporte_editorial as R
    nombre_doc = str(doc_info.get("nombre", "Documento"))
    analisis = [(k, d["nombre"], a.get("resultado") or {}) for k, d in por_agente.items() for a in d["analisis"] if isinstance(a.get("resultado"), dict)]
    chats = [(d["nombre"], c) for d in por_agente.values() for c in d["chats"]]
    con_info = [(k, n, r) for k, n, r in analisis if r.get("hallazgos") or r.get("senales")]
    score = round(sum(int(r.get("score", 0) or 0) for _, _, r in con_info) / len(con_info)) if con_info else None
    orden = {"crítica": 0, "critica": 0, "alta": 1, "media": 2, "baja": 3}
    senales = sorted([(n, s) for _, n, r in analisis for s in (r.get("senales") or []) if isinstance(s, dict)],
                     key=lambda x: orden.get(str(x[1].get("severidad", "")).lower(), 9))
    caps = []
    if analisis:
        col, _ = R.color_puntaje(score)
        sv = {k: sum(1 for _, s in senales if str(s.get("severidad", "")).lower().replace("í", "i") == k) for k in ("critica", "alta", "media", "baja")}
        lectura = R.parrafo(resumen_general.replace("**", ""), lead=True) + R.cifras(
            [(score if score is not None else "-", "Preparación", col), (sv["critica"], "Críticas", "#8E1B2E"), (sv["alta"], "Altas", "#C2571A"),
             (sv["media"], "Medias", "#A67C00"), (f"{len(con_info)}/{len(analisis)}", "Áreas con hallazgos", "#1B2F4B")])
        lectura += R.subtitulo("Preparación por área") + R.barras(sorted([(n, int(r.get("score", 0) or 0) if (r.get("hallazgos") or r.get("senales")) else None, "")
                                                                         for _, n, r in analisis], key=lambda x: (x[1] is None, x[1] or 0)))
        caps.append(("Lectura ejecutiva", f"{len(analisis)} áreas evaluadas", lectura))
        top = [s for s in senales if str(s[1].get("severidad", "")).lower() in ("crítica", "critica", "alta")][:12]
        if top:
            caps.append(("Alertas para revisar", f"{len(top)} señales críticas y altas", R.tarjetas(
                [{"sev": s.get("severidad"), "area": n, "titulo": s.get("titulo", ""), "texto": s.get("descripcion", ""),
                  "pie": ("Verificador: " + str((s.get("verificacion") or {}).get("estado", ""))) if isinstance(s.get("verificacion"), dict) else ""} for n, s in top])))
        preg = [(n, (p.get("pregunta") if isinstance(p, dict) else str(p))) for _, n, r in analisis for p in (r.get("preguntas") or [])][:12]
        if preg:
            caps.append(("Preguntas probables del directorio", "Para preparar la sesión", R.tarjetas(
                [{"color": "#0E7490", "etiqueta": f"Pregunta {i}", "area": n, "titulo": q} for i, (n, q) in enumerate(preg, 1) if q])))
    else:
        caps.append(("Lectura ejecutiva", "Informe con consultas al asistente", R.parrafo(resumen_general.replace("**", ""), lead=True)))
    if chats:
        caps.append(("Consultas al asistente", f"{len(chats)} conversaciones incluidas", R.tarjetas(
            [{"color": "#1B2F4B", "etiqueta": n, "titulo": c.get("pregunta", ""), "texto": c.get("respuesta", ""),
              "pie": ("Fuentes: pág. " + ", ".join(str(f.get("pagina", "?")) for f in (c.get("fuentes") or [])[:6])) if c.get("fuentes") else ""} for n, c in chats])))
    detalle = []
    for _, n, r in sorted(con_info, key=lambda x: int(x[2].get("score", 0) or 0)):
        detalle += R.subtitulo(f"{n} · {r.get('score', '-')}/100") + R.parrafo(str(r.get("resumen_ejecutivo") or ""))
        detalle += R.tarjetas([{"color": "#5F6877", "etiqueta": "Hallazgo", "titulo": h.get("titulo", ""), "texto": h.get("descripcion", ""),
                                "pie": f"pág. {h.get('pagina')}" if h.get("pagina") else ""} for h in (r.get("hallazgos") or []) if isinstance(h, dict)][:4])
    if detalle:
        caps.append(("Análisis detallado por área", "De menor a mayor puntaje", detalle))
    return R.reporte_pdf(
        {"kicker": "Informe para el directorio", "titulo": "Preparación de la sesión de directorio",
         "subtitulo": f"Hallazgos, alertas y preguntas sobre {nombre_doc}.", "documento": nombre_doc, "fecha": datetime.now().strftime("%d/%m/%Y"),
         "cifra": (f"{score}/100" if score is not None else f"{len(chats)}", "Preparación global" if score is not None else "Consultas incluidas")},
        caps, "Informe para el directorio")


def _construir_html_informe(doc_info, resumen_general, por_agente):
    fecha = datetime.now().strftime("%d/%m/%Y %H:%M")
    nombre_doc = _esc_html(doc_info.get("nombre", "Documento"))
    paginas = doc_info.get("paginas", "?")

    todos_analisis = []
    for key, data in por_agente.items():
        for a in data["analisis"]:
            r = a.get("resultado", {})
            if isinstance(r, dict):
                todos_analisis.append({"agente": key, "nombre": data["nombre"], "resultado": r})

    # FIX: el score global se calcula SOLO sobre agentes que evaluaron el
    # documento (con hallazgos o señales). Los "vacíos" (score 90 sin items)
    # no aportan información sobre la preparación real y distorsionarían el promedio.
    analisis_con_info = []
    for a in todos_analisis:
        r = a["resultado"]
        tiene_info = bool(r.get("hallazgos") or r.get("senales"))
        if tiene_info:
            analisis_con_info.append(a)

    n_evaluados = len(analisis_con_info)
    n_total = len(todos_analisis)

    if analisis_con_info:
        scores = [a["resultado"].get("score", 0) for a in analisis_con_info]
        score_global = round(sum(scores) / len(scores))
    else:
        score_global = 0

    score_global_label, score_global_color = _score_label(score_global)

    senales_criticas = []
    for a in todos_analisis:
        for s in (a["resultado"].get("senales") or []):
            if isinstance(s, dict):
                sev = (s.get("severidad") or "").lower()
                if sev in ("crítica", "critica", "alta"):
                    senales_criticas.append({
                        "agente": a["agente"], "nombre_agente": a["nombre"],
                        "titulo": s.get("titulo", ""), "descripcion": s.get("descripcion", ""),
                        "severidad": sev, "verificacion": s.get("verificacion"),
                        "severidad_original": s.get("severidad_original"),
                    })
    # Primero severidad; a igual severidad, los agentes especialistas antes que los transversales
    # (Riesgos/Estrategia). Máximo 2 por agente para que uno solo no ocupe la lista.
    senales_criticas.sort(key=lambda x: (SEVERIDAD_ORDEN.get(x["severidad"], 99), _es_integrador(x["agente"])))
    top_senales = [s for _, s in _repartir([(s["agente"], s) for s in senales_criticas], 10, max_por_agente=2)]
    top_senales.sort(key=lambda x: (SEVERIDAD_ORDEN.get(x["severidad"], 99), _es_integrador(x["agente"])))

    # Una pregunta por agente (empezando por los de menor puntaje), luego una segunda ronda, hasta 12.
    def _score_ord(a):
        try:
            return int(a["resultado"].get("score", 100))
        except (TypeError, ValueError):
            return 100
    todas_preguntas = []
    for a in sorted(todos_analisis, key=_score_ord):
        for p in (a["resultado"].get("preguntas") or []):
            txt = p.get("pregunta", "") if isinstance(p, dict) else str(p)
            if txt.strip():
                todas_preguntas.append((a["nombre"], txt.strip()))
    top_preguntas = _repartir(todas_preguntas, 12)

    from modulos_base import tabla_pdf as _tabla, color_texto as _color
    _titulo_seccion = '<p style="font-size:8pt;font-weight:bold;color:#1B2F4B;margin:8pt 0 2pt 0;">{}</p>'

    def _sev_celda(sev):
        return _color(str(sev).upper(), _severidad_color(sev))

    _ETQ_VERIF = {"respaldada": ("Verificada", "#2F6B4F"), "parcial": ("Verificada con reservas", "#A67C00"),
                  "no_respaldada": ("Sin respaldo en el documento", "#8E1B2E"),
                  "contradicha": ("El documento la contradice", "#8E1B2E")}

    def _marca_verif(s):
        v = s.get("verificacion") if isinstance(s, dict) else None
        if not isinstance(v, dict) or v.get("estado") not in _ETQ_VERIF:
            return ""
        txt, col = _ETQ_VERIF[v["estado"]]
        if s.get("severidad_original"):
            txt += f"; severidad original: {s['severidad_original']}"
        return f'<br/><span style="font-size:7.5pt;color:{col};">Verificador: {_esc_html(txt)}</span>'

    def bloque_senales_html(senales):
        if not senales: return ""
        filas = [[_sev_celda(s["severidad"]),
                  f'<b>{_esc_html(s["titulo"])}</b><br/><span style="color:#5F6877;">{_esc_html(s["descripcion"])}</span>{_marca_verif(s)}',
                  _esc_html(s["nombre_agente"])] for s in senales]
        return _tabla(["Severidad", "Señal detectada", "Área"], filas, ["12%", "68%", "20%"])

    def bloque_preguntas_html(preguntas):
        if not preguntas:
            return "<p style='color:#5F6877;'>No se generaron preguntas.</p>"
        filas = [[str(idx), _esc_html(p), _esc_html(agente_nombre)] for idx, (agente_nombre, p) in enumerate(preguntas, 1)]
        return _tabla(["N°", "Pregunta probable", "Área"], filas, ["6%", "74%", "20%"])

    def _barra_puntaje(score, color):
        try:
            s = max(0, min(100, int(score)))
        except (TypeError, ValueError):
            s = 0
        if s >= 100:
            return f'<table width="100%" cellpadding="0" cellspacing="0"><tr><td bgcolor="{color}" style="font-size:2pt;line-height:4pt;">&nbsp;</td></tr></table>'
        if s <= 0:
            return '<table width="100%" cellpadding="0" cellspacing="0"><tr><td bgcolor="#E6EAF0" style="font-size:2pt;line-height:4pt;">&nbsp;</td></tr></table>'
        return (f'<table width="100%" cellpadding="0" cellspacing="0"><tr><td width="{s}%" bgcolor="{color}" style="font-size:2pt;line-height:4pt;">&nbsp;</td>'
                f'<td bgcolor="#E6EAF0" style="font-size:2pt;line-height:4pt;">&nbsp;</td></tr></table>')

    def _lista(items, campo):
        textos = []
        for x in (items or []):
            txt = x if isinstance(x, str) else (x.get(campo, "") if isinstance(x, dict) else "")
            if str(txt).strip():
                textos.append(str(txt).strip())
        if not textos:
            return ""
        return "<ul>" + "".join(f"<li>{_esc_html(t)}</li>" for t in textos) + "</ul>"

    def render_analisis_agente(r, score):
        sc_label, sc_color = _score_label(score)
        resumen_html = _render_markdown_a_html(r.get("resumen_ejecutivo", "Sin resumen ejecutivo."))
        out = (f'<table width="100%" cellpadding="0" cellspacing="0"><tr>'
               f'<td width="14%" style="font-size:16pt;font-weight:bold;color:{sc_color};">{score}<span style="font-size:8pt;color:#5F6877;font-weight:normal;"> /100</span></td>'
               f'<td width="26%" style="font-size:9pt;font-weight:bold;color:{sc_color};">{sc_label}</td>'
               f'<td>{_barra_puntaje(score, sc_color)}</td></tr></table>')
        out += f'<div style="color:#2B2F36;font-size:9.5pt;line-height:1.45;margin-top:4pt;">{resumen_html}</div>'
        hallazgos = []
        for h in (r.get("hallazgos") or []):
            if isinstance(h, str): h = {"titulo": h, "descripcion": ""}
            if isinstance(h, dict):
                hallazgos.append([f'<b>{_esc_html(h.get("titulo", ""))}</b>', _esc_html(h.get("descripcion", ""))])
        if hallazgos:
            out += _titulo_seccion.format("Hallazgos") + _tabla(["Hallazgo", "Detalle"], hallazgos, ["30%", "70%"])
        senales = []
        for s in (r.get("senales") or []):
            if isinstance(s, str): s = {"titulo": s, "descripcion": "", "severidad": "media"}
            if isinstance(s, dict):
                senales.append([_sev_celda(s.get("severidad", "")),
                                f'<b>{_esc_html(s.get("titulo", ""))}</b><br/><span style="color:#5F6877;">{_esc_html(s.get("descripcion", ""))}</span>{_marca_verif(s)}'])
        if senales:
            out += _titulo_seccion.format("Señales detectadas") + _tabla(["Severidad", "Señal"], senales, ["13%", "87%"])
        for titulo, items, campo in (("Omisiones", r.get("omisiones"), "descripcion"),
                                     ("Preguntas probables", r.get("preguntas"), "pregunta"),
                                     ("Recomendaciones", r.get("recomendaciones"), "descripcion")):
            lst = _lista(items, campo)
            if lst:
                out += _titulo_seccion.format(titulo) + lst
        return out

    bloques_agentes = ""
    for key, data in por_agente.items():
        nombre = _esc_html(data["nombre"])
        analisis_html = ""
        for a in data["analisis"]:
            r = a.get("resultado", {})
            if not isinstance(r, dict): r = {}
            analisis_html += render_analisis_agente(r, r.get("score", 0))
        chats_html = ""
        for c in data["chats"]:
            pregunta_limpia = _limpiar_unicode(str(c.get("pregunta", "")))
            v = c.get("verificacion") if isinstance(c.get("verificacion"), dict) else None
            sello = ""
            if v and v.get("estado"):
                col = {"verificada": "#2F6B4F", "con_reservas": "#A67C00"}.get(v["estado"], "#5F6877")
                sello = (f'<div style="font-size:7.5pt;color:{col};margin-top:3pt;"><b>{_esc_html(v.get("etiqueta") or v["estado"])}</b>'
                         f' &middot; {_esc_html(str(v.get("resumen") or ""))}</div>')
            chats_html += (
                f'<table width="100%" cellpadding="0" cellspacing="0" style="margin:4pt 0;"><tr>'
                f'<td style="background-color:#F3F5F8;border-left:3pt solid #1B2F4B;padding:5pt 8pt;">'
                f'<b style="color:#1B2F4B;">Consulta:</b> {_esc_html(pregunta_limpia)}'
                f'<div style="font-size:9pt;color:#2B2F36;margin-top:3pt;">{_render_markdown_a_html(str(c.get("respuesta", "")))}</div>'
                f'{sello}</td></tr></table>'
            )
        bloques_agentes += (
            f'<h3 style="font-size:11pt;margin:14pt 0 4pt 0;padding-bottom:2pt;border-bottom:0.75pt solid #C9D0DA;">{nombre}</h3>'
            f'{analisis_html}'
            f'{(_titulo_seccion.format("Conversaciones sobre este tema") + chats_html) if chats_html else ""}'
        )

    from modulos_base import CSS_PDF, CLASIFICACION
    sec_criticos = (
        "<h2>02 &nbsp; ALERTAS PARA REVISAR</h2>" + bloque_senales_html(top_senales)) if top_senales else ""
    sec_preguntas = (
        "<h2>03 &nbsp; ASUNTOS PARA LA SESI&Oacute;N</h2>" + bloque_preguntas_html(top_preguntas)) if top_preguntas else ""
    # Gráfico de barras con los puntajes reales por área (sin completar cifras financieras faltantes).
    filas_area = []
    for area in sorted(analisis_con_info, key=_score_ord):
        try:
            puntaje = max(0, min(100, int(area["resultado"].get("score", 0))))
        except (TypeError, ValueError):
            puntaje = 0
        ancho_restante = 100 - puntaje
        barra = (f"<table width='100%' cellpadding='0' cellspacing='0'><tr><td width='{puntaje}%' bgcolor='#7565E8' style='font-size:5pt;'>&nbsp;</td>"
                 f"<td width='{ancho_restante}%' bgcolor='#E6EAF0' style='font-size:5pt;'>&nbsp;</td></tr></table>")
        filas_area.append(f"<tr><td width='30%'>{_esc_html(area['nombre'])}</td><td width='58%'>{barra}</td><td width='12%' align='right'><b>{puntaje}/100</b></td></tr>")
    grafico_areas = ("<h2>04 &nbsp; PREPARACI&Oacute;N POR &Aacute;REA</h2>"
                     + "<table width='100%' cellpadding='5' cellspacing='0'>" + "".join(filas_area) + "</table>") if filas_area else ""

    # Informe solo con conversaciones (sin análisis de agentes): no se muestra un "0/100" engañoso.
    n_chats = sum(len(d["chats"]) for d in por_agente.values())
    tiles_html = f'''<table class="tile" width="100%"><tr>
  <td><span class="big" style="color:{score_global_color};">{score_global}/100</span><br/>Preparaci&oacute;n global<br/><span class="small">{score_global_label}</span></td>
  <td><span class="big">{n_evaluados}/{n_total}</span><br/>Agentes con hallazgos<br/><span class="small">&Aacute;reas evaluadas</span></td>
  <td><span class="big">{len(senales_criticas)}</span><br/>Se&ntilde;ales cr&iacute;ticas y altas<br/><span class="small">Para revisar</span></td>
  <td><span class="big">{paginas}</span><br/>P&aacute;ginas fuente<br/><span class="small">Documento analizado</span></td>
</tr></table>''' if todos_analisis else ""
    if not todos_analisis:
        resumen_general = (f"Este informe re\u00fane {n_chats} consulta(s) hechas al asistente sobre el documento, con sus fuentes. "
                           "No incluye la evaluaci\u00f3n por \u00e1reas: para agregarla, usa \u00abAgregar al informe\u00bb en Hallazgos.")
    html_completo = f'''<!DOCTYPE html>
<html lang="es">
<head>
<meta http-equiv="Content-Type" content="text/html; charset=UTF-8"/>
<title>Informe para Directorio - {nombre_doc}</title>
<style>
{CSS_PDF}
  ul, ol {{ margin: 6px 0 10px 22px; padding: 0; }}
  li {{ margin-bottom: 4px; color: #2B2F36; }}
</style>
</head>
<body>
<div id="pdf_cab"><table width="100%"><tr><td class="cab"><b>DIRECTA</b> &nbsp;|&nbsp; Gerencia General</td><td class="cab" align="right">Informe de Preparaci&oacute;n para Directorio</td></tr></table></div>
<div id="pdf_pie"><table width="100%"><tr><td class="pie">{CLASIFICACION}</td><td class="pie" align="right">P&aacute;gina <pdf:pagenumber/> de <pdf:pagecount/></td></tr></table></div>

<table class="brand" width="100%"><tr><td><b>DIRECTA</b> &nbsp;/&nbsp; INTELIGENCIA PARA DIRECTORIOS</td><td align="right">GERENCIA GENERAL</td></tr></table>
<table class="portada" width="100%"><tr><td>
  <span class="eyebrow">GERENCIA GENERAL &nbsp;|&nbsp; DIRECTA</span><br/>
  <span class="tit">Informe de Preparaci&oacute;n Pre-Directorio</span><br/>
  <span class="subtit">An&aacute;lisis del documento para la reuni&oacute;n de directorio</span>
</td></tr></table>
<table class="band" width="100%"><tr><td>INFORME EJECUTIVO &nbsp;/&nbsp; PREPARACI&Oacute;N PARA SESI&Oacute;N</td></tr></table><br/><table class="meta" width="100%">
  <tr><td class="k">Documento</td><td>{nombre_doc}</td><td class="k">P&aacute;ginas</td><td>{paginas}</td></tr>
  <tr><td class="k">Fecha de emisi&oacute;n</td><td>{fecha}</td><td class="k">Clasificaci&oacute;n</td><td>Confidencial</td></tr>
</table>

{tiles_html}
<h2>01 &nbsp; LECTURA EJECUTIVA</h2>
<table class="nota" width="100%"><tr><td>{_render_markdown_a_html(resumen_general)}</td></tr></table>
{sec_criticos}

{sec_preguntas}

{grafico_areas}

<pdf:nextpage/><h2>05 &nbsp; AN&Aacute;LISIS DETALLADO POR &Aacute;REA</h2>
{bloques_agentes if bloques_agentes else "<p><i>Sin an&aacute;lisis disponibles.</i></p>"}

</body>
</html>'''

    return html_completo


# Reintento ante cortes de conexión con Supabase en la lectura de fragmentos de cada ola
seleccionar_chunks_para_grupo = _reintentar_db(seleccionar_chunks_para_grupo)
