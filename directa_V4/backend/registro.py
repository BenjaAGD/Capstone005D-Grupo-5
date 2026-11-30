# -*- coding: utf-8 -*-
"""Identificador por petición y registro de errores para los logs de Render.

- Cada petición recibe un id (o conserva el X-Request-ID que trae, si es válido) y lo devuelve en la
  cabecera X-Request-ID. Si la app muestra un error, ese id permite encontrarlo en los logs.
- Se registran las respuestas 5xx y las excepciones no controladas: id, método, ruta SIN la consulta,
  código y duración. Nunca se registran tokens, cabeceras, cuerpos ni parámetros de búsqueda.
"""
import contextvars
import json
import re
import time
import traceback
import uuid

ID_PETICION = contextvars.ContextVar("directa_id_peticion", default=None)
_ID_VALIDO = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _id_entrante(headers):
    for k, v in headers:
        if k.lower() == b"x-request-id":
            valor = v.decode("latin-1").strip()
            if _ID_VALIDO.match(valor):
                return valor
    return None


class IdentificadorPeticion:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        rid = _id_entrante(scope.get("headers") or []) or uuid.uuid4().hex[:16]
        token = ID_PETICION.set(rid)
        inicio = time.perf_counter()
        estado = []

        async def enviar(m):
            if m["type"] == "http.response.start":
                estado.append(m["status"])
                m = dict(m)
                m["headers"] = list(m.get("headers") or []) + [(b"x-request-id", rid.encode("latin-1"))]
            await send(m)

        metodo, ruta = scope.get("method", ""), scope.get("path", "")
        try:
            await self.app(scope, receive, enviar)
        except Exception as e:  # noqa: BLE001 - se registra y se responde 500 con el id
            ms = int((time.perf_counter() - inicio) * 1000)
            print(f"[ERROR] id={rid} {metodo} {ruta} -> excepción {type(e).__name__}: {str(e)[:200]} ({ms} ms)", flush=True)
            print("".join(traceback.format_exception(type(e), e, e.__traceback__))[-2000:], flush=True)
            if estado:
                raise  # la respuesta ya empezó: no se puede cambiar
            cuerpo = json.dumps({"ok": False, "error": "Algo no salió bien. Intenta nuevamente en unos segundos.",
                                 "id": rid}).encode("utf-8")
            await send({"type": "http.response.start", "status": 500,
                        "headers": [(b"content-type", b"application/json"), (b"x-request-id", rid.encode("latin-1"))]})
            await send({"type": "http.response.body", "body": cuerpo})
        else:
            if estado and estado[0] >= 500:
                ms = int((time.perf_counter() - inicio) * 1000)
                print(f"[ERROR] id={rid} {metodo} {ruta} -> {estado[0]} ({ms} ms)", flush=True)
        finally:
            ID_PETICION.reset(token)
