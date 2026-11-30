# -*- coding: utf-8 -*-
"""Identificador por petición (X-Request-ID) y registro de errores sin datos sensibles (registro.py).
Ejecutar desde backend/:   python -m unittest test_registro -v
"""
import io
import unittest
from contextlib import redirect_stdout

from fastapi import FastAPI
from fastapi.testclient import TestClient

import registro


def crear_app():
    app = FastAPI()
    app.add_middleware(registro.IdentificadorPeticion)

    @app.get("/api/ok")
    def ok(): return {"ok": True, "id": registro.ID_PETICION.get()}

    @app.get("/api/falla")
    def falla(): raise RuntimeError("se cayó el cálculo")

    @app.get("/api/servicio")
    def servicio():
        from fastapi.responses import JSONResponse
        return JSONResponse({"ok": False}, status_code=503)

    return app


class PruebasRegistro(unittest.TestCase):
    def setUp(self):
        self.http = TestClient(crear_app(), raise_server_exceptions=False)

    def test_cada_respuesta_lleva_su_id(self):
        r = self.http.get("/api/ok")
        rid = r.headers.get("x-request-id")
        self.assertRegex(rid, r"^[0-9a-f]{16}$")
        self.assertEqual(r.json()["id"], rid, "el código de la ruta conoce el id")
        self.assertNotEqual(self.http.get("/api/ok").headers["x-request-id"], rid)

    def test_conserva_un_id_valido_y_reemplaza_uno_raro(self):
        self.assertEqual(self.http.get("/api/ok", headers={"X-Request-ID": "app-123456789"}).headers["x-request-id"],
                         "app-123456789")
        raro = self.http.get("/api/ok", headers={"X-Request-ID": "<script>alert(1)</script>"}).headers["x-request-id"]
        self.assertRegex(raro, r"^[0-9a-f]{16}$")

    def test_los_errores_quedan_con_id_y_sin_datos_sensibles(self):
        with redirect_stdout(io.StringIO()) as salida:
            r = self.http.get("/api/falla?q=dato-confidencial", headers={"Authorization": "Bearer token-secreto"})
        self.assertEqual(r.status_code, 500)
        log = salida.getvalue()
        self.assertIn(f"[ERROR] id={r.headers['x-request-id']} GET /api/falla", log)
        self.assertIn("RuntimeError", log)
        self.assertNotIn("token-secreto", log)
        self.assertNotIn("dato-confidencial", log, "la consulta no se registra")

    def test_respuesta_5xx_se_registra(self):
        with redirect_stdout(io.StringIO()) as salida:
            r = self.http.get("/api/servicio")
        self.assertIn(f"id={r.headers['x-request-id']} GET /api/servicio -> 503", salida.getvalue())

    def test_respuesta_normal_no_ensucia_el_log(self):
        with redirect_stdout(io.StringIO()) as salida:
            self.http.get("/api/ok")
        self.assertEqual(salida.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
