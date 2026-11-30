# -*- coding: utf-8 -*-
"""Pruebas de la auditoría de accesos (seguridad.RegistroAuditoria y GET /api/auditoria).
Supabase es simulado: sin llaves ni red.
Ejecutar desde backend/:   python -m unittest test_auditoria -v
"""
import io
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace

from fastapi import FastAPI, Form
from fastapi.testclient import TestClient

import seguridad
from test_seguridad import EMPRESA_A, EMPRESA_B, SupabaseFalso

CAMPOS = {"accedido_en", "usuario_id", "empresa_rut", "document_id", "accion", "metodo", "ruta",
          "resultado", "codigo_http"}


class Reloj:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def crear_app(real, auditoria):
    app = FastAPI()
    app.add_middleware(seguridad.AutenticacionDirecta, obtener_cliente=lambda: real, auditoria=auditoria)

    @app.get("/api/documentos")
    def listar(): return {"docs": []}

    @app.get("/api/dashboard/{document_id}")
    def dash(document_id: str): return {"id": document_id}

    @app.get("/api/progreso/{document_id}")
    def progreso(document_id: str): return {"fase": "listo"}

    @app.get("/api/dashboard-comparar/{a}/{b}")
    def comparar(a: str, b: str): return {"ok": True}

    @app.post("/api/consultar/")
    def consultar(document_id: str = Form(...), pregunta: str = Form(...)): return {"ok": True}

    @app.delete("/api/documentos/{document_id}")
    def borrar(document_id: str): return {"ok": True}

    @app.get("/api/dashboard/{document_id}/falla")
    def falla(document_id: str): raise RuntimeError("error interno")

    return app


class PruebasAuditoria(unittest.TestCase):
    def setUp(self):
        self.real = SupabaseFalso()
        self.reloj = Reloj()
        self.registro = seguridad.RegistroAuditoria(lambda: self.real, en_segundo_plano=False, ahora=self.reloj)
        self.http = TestClient(crear_app(self.real, self.registro), raise_server_exceptions=False)

    def filas(self):
        return [x[2] for x in self.real.registro if x[0] == "insert" and x[1] == "auditoria_accesos"]

    def todas(self):
        return [f for lote in self.filas() for f in (lote if isinstance(lote, list) else [lote])]

    def con(self, token):
        return {"Authorization": f"Bearer {token}"}

    def test_acceso_autorizado(self):
        r = self.http.get("/api/dashboard/doc-a", headers=self.con("tok-a"))
        self.assertEqual(r.status_code, 200)
        [fila] = self.todas()
        self.assertEqual(set(fila), CAMPOS, "solo esos campos: nada de tokens ni contenido")
        self.assertEqual((fila["usuario_id"], fila["empresa_rut"], fila["document_id"]), ("u-a", EMPRESA_A, "doc-a"))
        self.assertEqual((fila["accion"], fila["resultado"], fila["codigo_http"]), ("ver", "permitido", 200))
        self.assertEqual(fila["metodo"], "GET")
        self.assertEqual(fila["ruta"], "/api/dashboard/doc-a")
        self.assertRegex(fila["accedido_en"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}.*\+00:00$")

    def test_acceso_denegado_a_documento_de_otra_empresa(self):
        r = self.http.get("/api/dashboard/doc-b", headers=self.con("tok-a"))
        self.assertEqual(r.status_code, 404)
        [fila] = self.todas()
        self.assertEqual((fila["usuario_id"], fila["empresa_rut"], fila["document_id"]), ("u-a", EMPRESA_A, "doc-b"))
        self.assertEqual((fila["resultado"], fila["codigo_http"]), ("denegado", 404))

    def test_intento_sin_sesion(self):
        r = self.http.get("/api/dashboard/doc-a")
        self.assertEqual(r.status_code, 401)
        [fila] = self.todas()
        self.assertIsNone(fila["usuario_id"])
        self.assertIsNone(fila["empresa_rut"])
        self.assertEqual((fila["document_id"], fila["resultado"], fila["codigo_http"]), ("doc-a", "denegado", 401))

    def test_token_invalido(self):
        self.http.get("/api/dashboard/doc-a", headers=self.con("tok-falso"))
        [fila] = self.todas()
        self.assertEqual((fila["resultado"], fila["codigo_http"]), ("denegado", 401))

    def test_consulta_al_documento_desde_formulario(self):
        r = self.http.post("/api/consultar/", data={"document_id": "doc-a", "pregunta": "¿Margen?"},
                           headers=self.con("tok-a"))
        self.assertEqual(r.status_code, 200)
        [fila] = self.todas()
        self.assertEqual((fila["accion"], fila["document_id"], fila["metodo"]), ("consultar", "doc-a", "POST"))
        self.assertNotIn("Margen", str(fila), "la pregunta no se guarda")

    def test_eliminar_y_comparar_dos_documentos(self):
        self.http.delete("/api/documentos/doc-a", headers=self.con("tok-a"))
        self.assertEqual(self.todas()[-1]["accion"], "eliminar")
        self.http.get("/api/dashboard-comparar/doc-a/doc-a", headers=self.con("tok-a"))
        self.assertEqual(self.todas()[-1]["document_id"], "doc-a")

    def test_error_interno_queda_como_error(self):
        r = self.http.get("/api/dashboard/doc-a/falla", headers=self.con("tok-a"))
        self.assertEqual(r.status_code, 500)
        fila = self.todas()[-1]
        self.assertEqual((fila["resultado"], fila["codigo_http"]), ("error", 500))

    def test_sin_documento_no_se_registra(self):
        self.http.get("/api/documentos", headers=self.con("tok-a"))
        self.assertEqual(self.todas(), [])

    def test_no_registra_el_sondeo_del_avance(self):
        self.http.get("/api/progreso/doc-a", headers=self.con("tok-a"))
        self.assertEqual(self.todas(), [])

    def test_el_mismo_acceso_seguido_se_guarda_una_vez(self):
        for _ in range(3):
            self.http.get("/api/dashboard/doc-a", headers=self.con("tok-a"))
        self.assertEqual(len(self.todas()), 1)
        self.reloj.t += 61
        self.http.get("/api/dashboard/doc-a", headers=self.con("tok-a"))
        self.assertEqual(len(self.todas()), 2)

    def test_si_falta_la_tabla_la_app_sigue_funcionando(self):
        def insert_falla(*a, **k):
            raise Exception('relation "public.auditoria_accesos" does not exist')

        tabla_original = self.real.table
        self.real.table = lambda n: SimpleNamespace(insert=insert_falla) if n == "auditoria_accesos" else tabla_original(n)
        with redirect_stdout(io.StringIO()) as salida:
            r = self.http.get("/api/dashboard/doc-a", headers=self.con("tok-a"))
        self.assertEqual(r.status_code, 200)
        self.assertIn("migracion_v11", salida.getvalue())

    def test_acciones_por_ruta(self):
        a = seguridad.accion_de
        self.assertEqual(a("POST", "/api/subir-informe/"), "subir")
        self.assertEqual(a("POST", "/api/dashboard/doc-a/pdf"), "descargar")
        self.assertEqual(a("GET", "/api/documentos/doc-a/original"), "descargar")
        self.assertEqual(a("POST", "/api/analisis-reintentar/doc-a"), "analizar")
        self.assertEqual(a("POST", "/api/preparar-reunion/doc-a/respuestas"), "consultar")
        self.assertEqual(a("GET", "/api/documentos/doc-a/lectura"), "ver")
        self.assertEqual(a("GET", "/api/auditoria"), "ver_auditoria")
        self.assertEqual(seguridad.resultado_de(302), "permitido")
        self.assertEqual(seguridad.resultado_de(403), "denegado")
        self.assertEqual(seguridad.resultado_de(422), "error")


class ConsultaAuditoria:
    def __init__(self, filas):
        self.filas, self.filtros, self.orden, self.limite = filas, [], None, None

    def select(self, *_a, **_k): return self
    def eq(self, c, v): self.filtros.append((c, v)); return self
    def order(self, c, desc=False): self.orden = (c, desc); return self
    def limit(self, n): self.limite = n; return self

    def execute(self):
        filas = [f for f in self.filas if all(f.get(c) == v for c, v in self.filtros)]
        return SimpleNamespace(data=filas[: self.limite])


class PruebasEndpointAuditoria(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_analisis_documentos import _main_de_prueba
        cls.main = _main_de_prueba()

    def test_solo_muestra_los_registros_de_la_empresa(self):
        m = self.main
        filas = [{"empresa_rut": EMPRESA_A, "document_id": "doc-a", "accion": "ver"},
                 {"empresa_rut": EMPRESA_B, "document_id": "doc-b", "accion": "ver"},
                 {"empresa_rut": EMPRESA_A, "document_id": "doc-a2", "accion": "subir"}]
        consultas = []
        original = m.supabase
        m.supabase = SimpleNamespace(table=lambda n: consultas.append(ConsultaAuditoria(filas)) or consultas[-1])
        token = seguridad.EMPRESA_ACTUAL.set(EMPRESA_A)
        try:
            r = m.ver_auditoria()
            self.assertTrue(r["ok"])
            self.assertEqual({f["empresa_rut"] for f in r["registros"]}, {EMPRESA_A})
            self.assertEqual(len(r["registros"]), 2)
            self.assertEqual(consultas[-1].orden, ("accedido_en", True))
            r = m.ver_auditoria(document_id="doc-a", limite=5000)
            self.assertEqual([f["document_id"] for f in r["registros"]], ["doc-a"])
            self.assertEqual(consultas[-1].limite, 200, "como máximo 200 registros")
        finally:
            seguridad.EMPRESA_ACTUAL.reset(token)
            m.supabase = original

    def test_sin_empresa_no_muestra_nada(self):
        self.assertFalse(self.main.ver_auditoria()["ok"])


if __name__ == "__main__":
    unittest.main()
