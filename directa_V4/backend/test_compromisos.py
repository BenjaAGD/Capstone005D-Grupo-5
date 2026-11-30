# -*- coding: utf-8 -*-
"""Plan de acción compartido por empresa (GET/PUT /api/dashboard/{id}/acciones, migracion_v12).
Supabase es simulado: sin llaves ni red.
Ejecutar desde backend/:   python -m unittest test_compromisos -v
"""
import io
import os
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import dotenv

dotenv.load_dotenv = lambda *a, **k: False  # las pruebas nunca leen el .env real
for _k, _v in {"NVIDIA_API_KEY": "nvapi-prueba", "SUPABASE_URL": "https://ejemplo.supabase.co",
               "SUPABASE_SERVICE_ROLE_KEY": "clave-prueba"}.items():
    os.environ.setdefault(_k, _v)  # llaves falsas: sin red ni llaves reales

import dashboard  # noqa: E402
import seguridad

EMPRESA_A, EMPRESA_B = "76123456-0", "99999999-9"


class ConsultaPlan:
    def __init__(self, bd):
        self.bd, self.filtros = bd, []

    def select(self, *_a, **_k): return self
    def limit(self, *_): return self
    def eq(self, c, v): self.filtros.append((c, v)); return self

    def upsert(self, fila, on_conflict=None):
        self.bd.upserts.append((fila, on_conflict))
        self.bd.filas[(fila["document_id"], fila["recomendacion_id"])] = dict(fila)
        return self

    def execute(self):
        if self.bd.sin_tabla:
            raise Exception('relation "public.plan_acciones" does not exist')
        datos = [f for f in self.bd.filas.values() if all(f.get(c) == v for c, v in self.filtros)]
        return SimpleNamespace(data=datos)


class SupabasePlan:
    def __init__(self):
        self.filas, self.upserts, self.sin_tabla = {}, [], False

    def table(self, nombre):
        assert nombre == "plan_acciones", nombre
        return ConsultaPlan(self)


def crear_app(sb):
    app = FastAPI()

    @app.middleware("http")
    async def sesion_de_prueba(request: Request, siguiente):
        # En producción la pone seguridad.AutenticacionDirecta a partir del token.
        empresa = request.headers.get("x-empresa-prueba")
        t1 = seguridad.EMPRESA_ACTUAL.set(empresa)
        t2 = seguridad.USUARIO_ACTUAL.set("u-1" if empresa else None)
        try:
            return await siguiente(request)
        finally:
            seguridad.EMPRESA_ACTUAL.reset(t1)
            seguridad.USUARIO_ACTUAL.reset(t2)

    app.include_router(dashboard.crear_router(lambda: sb))
    return app


class PruebasPlanDeAccion(unittest.TestCase):
    def setUp(self):
        self._cacheado = dashboard.dashboard_cacheado
        dashboard.dashboard_cacheado = lambda sb, doc, refrescar=False: (
            {"recomendaciones": [{"id": "rec-1"}, {"id": "rec-2"}]} if doc == "doc-a" else None)
        self.sb = SupabasePlan()
        self.http = TestClient(crear_app(self.sb))
        self.a = {"x-empresa-prueba": EMPRESA_A}
        self.b = {"x-empresa-prueba": EMPRESA_B}

    def tearDown(self):
        dashboard.dashboard_cacheado = self._cacheado

    def guardar(self, cuerpo, rec="rec-1", headers=None):
        return self.http.put(f"/api/dashboard/doc-a/acciones/{rec}", json=cuerpo, headers=headers or self.a)

    def test_guardar_y_leer_para_la_empresa(self):
        r = self.guardar({"responsable": "Gerencia de Finanzas", "fecha": "2026-12-15", "estado": "curso"})
        self.assertEqual(r.json(), {"ok": True, "disponible": True})
        fila, conflicto = self.sb.upserts[-1]
        self.assertEqual(conflicto, "document_id,recomendacion_id")
        self.assertEqual((fila["empresa_rut"], fila["actualizado_por"], fila["fecha_limite"]), (EMPRESA_A, "u-1", "2026-12-15"))
        d = self.http.get("/api/dashboard/doc-a/acciones", headers=self.a).json()
        self.assertTrue(d["disponible"])
        self.assertEqual(d["acciones"]["rec-1"]["responsable"], "Gerencia de Finanzas")
        self.assertEqual(d["acciones"]["rec-1"]["estado"], "curso")

    def test_otra_empresa_no_ve_el_plan(self):
        self.guardar({"responsable": "Finanzas", "fecha": "", "estado": "pendiente"})
        d = self.http.get("/api/dashboard/doc-a/acciones", headers=self.b).json()
        self.assertEqual(d["acciones"], {})

    def test_la_empresa_sale_de_la_sesion_no_del_cuerpo(self):
        self.guardar({"responsable": "x", "estado": "pendiente", "empresa_rut": EMPRESA_B})
        self.assertEqual(self.sb.upserts[-1][0]["empresa_rut"], EMPRESA_A)

    def test_sin_fecha_no_se_inventa_una(self):
        self.guardar({"responsable": "", "fecha": "", "estado": "pendiente"})
        self.assertIsNone(self.sb.upserts[-1][0]["fecha_limite"])
        self.assertEqual(self.sb.upserts[-1][0]["responsable"], "")

    def test_validaciones(self):
        self.assertEqual(self.guardar({"estado": "vencida"}).status_code, 400, "vencida se calcula, no se guarda")
        self.assertEqual(self.guardar({"estado": "pendiente", "fecha": "15/12/2026"}).status_code, 400)
        self.assertEqual(self.guardar({"estado": "pendiente"}, rec="no-existe").status_code, 404)
        self.assertEqual(self.http.put("/api/dashboard/doc-a/acciones/rec-1", json={"estado": "hecho"}).status_code, 401)
        self.assertEqual(self.http.get("/api/dashboard/doc-a/acciones").status_code, 401)

    def test_sin_la_migracion_la_app_sigue_en_el_telefono(self):
        self.sb.sin_tabla = True
        with redirect_stdout(io.StringIO()):
            d = self.http.get("/api/dashboard/doc-a/acciones", headers=self.a).json()
            g = self.guardar({"estado": "hecho"}).json()
        self.assertEqual((d["ok"], d["disponible"]), (True, False))
        self.assertEqual((g["ok"], g["disponible"]), (False, False))


if __name__ == "__main__":
    unittest.main()
