# -*- coding: utf-8 -*-
"""Pruebas de la configuración CORS de main.py (sin llaves ni red).
Ejecutar desde backend/:   python -m unittest test_cors -v
"""
import os
import unittest

from fastapi.testclient import TestClient

from test_analisis_documentos import _main_de_prueba

PREFLIGHT = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "authorization, content-type"}


def cargar(**env):
    for k in ("CORS_ORIGINS", "CORS_PERMITIR_LOCALHOST"):
        os.environ.pop(k, None)
    os.environ.update(env)
    try:
        return _main_de_prueba()
    finally:
        for k in env:
            os.environ.pop(k, None)


class PruebasCorsDesarrollo(unittest.TestCase):
    """Configuración por defecto: sin dominios web, solo localhost para flutter run -d chrome."""

    @classmethod
    def setUpClass(cls):
        cls.main = cargar()
        cls.http = TestClient(cls.main.app)

    def test_ya_no_acepta_cualquier_origen(self):
        r = self.http.options("/api/consultar/", headers={"Origin": "https://sitio-ajeno.example", **PREFLIGHT})
        self.assertNotEqual(r.status_code, 200)
        self.assertNotIn("access-control-allow-origin", r.headers)
        r = self.http.get("/api/documentos", headers={"Origin": "https://sitio-ajeno.example"})
        self.assertNotIn("access-control-allow-origin", r.headers)

    def test_localhost_de_desarrollo_si(self):
        for origen in ("http://localhost:5173", "http://127.0.0.1:8081", "http://localhost"):
            r = self.http.options("/api/consultar/", headers={"Origin": origen, **PREFLIGHT})
            self.assertEqual(r.status_code, 200, origen)
            self.assertEqual(r.headers.get("access-control-allow-origin"), origen)
            permitidos = r.headers.get("access-control-allow-headers", "").lower()
            self.assertIn("authorization", permitidos)
            self.assertIn("content-type", permitidos)

    def test_no_se_confunde_con_dominios_parecidos(self):
        for origen in ("http://localhost.ataque.example", "https://ataque.example/localhost", "http://127.0.0.1.ataque.example"):
            r = self.http.options("/api/consultar/", headers={"Origin": origen, **PREFLIGHT})
            self.assertNotIn("access-control-allow-origin", r.headers, origen)

    def test_sin_credenciales_ni_metodos_de_mas(self):
        r = self.http.options("/api/consultar/", headers={"Origin": "http://localhost:5173", **PREFLIGHT})
        self.assertNotIn("access-control-allow-credentials", r.headers)
        metodos = r.headers.get("access-control-allow-methods", "")
        for m in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            self.assertIn(m, metodos)
        r = self.http.options("/api/consultar/", headers={
            "Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-encabezado-raro"})
        self.assertNotEqual(r.status_code, 200, "encabezados que la app no usa se rechazan")

    def test_peticion_con_autenticacion_rechazada_se_puede_leer(self):
        # Sin token: 401 del middleware de seguridad, con el encabezado CORS para que la app web lea el error.
        r = self.http.get("/api/documentos", headers={"Origin": "http://localhost:5173"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.headers.get("access-control-allow-origin"), "http://localhost:5173")

    def test_sin_origin_no_cambia_nada(self):
        # La app de Android no envía Origin: el backend responde igual que siempre.
        r = self.http.get("/api/documentos")
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("access-control-allow-origin", r.headers)


class PruebasCorsProduccion(unittest.TestCase):
    """Con un dominio web propio y sin localhost."""

    @classmethod
    def setUpClass(cls):
        cls.main = cargar(CORS_ORIGINS="https://directa.ejemplo.cl, https://app.ejemplo.cl/", CORS_PERMITIR_LOCALHOST="0")
        cls.http = TestClient(cls.main.app)

    def test_solo_los_dominios_configurados(self):
        self.assertEqual(self.main.CORS_ORIGINS, ["https://directa.ejemplo.cl", "https://app.ejemplo.cl"])
        for origen in ("https://directa.ejemplo.cl", "https://app.ejemplo.cl"):
            r = self.http.options("/api/consultar/", headers={"Origin": origen, **PREFLIGHT})
            self.assertEqual(r.headers.get("access-control-allow-origin"), origen)
        r = self.http.options("/api/consultar/", headers={"Origin": "http://localhost:5173", **PREFLIGHT})
        self.assertNotIn("access-control-allow-origin", r.headers)


if __name__ == "__main__":
    unittest.main()
