# -*- coding: utf-8 -*-
"""Aislamiento entre empresas en lo que NO pasa por la tabla documentos: valoraciones, lecciones,
perfil de tono (persistencia.Tabla) y listas de documentos en JSON (middleware).
Sin llaves ni red: se usa el guardado local en una carpeta temporal y un Supabase falso.
Ejecutar desde backend/:   python -m unittest test_aislamiento -v
"""
import io
import os
import shutil
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from types import SimpleNamespace

from fastapi.testclient import TestClient

import dotenv

dotenv.load_dotenv = lambda *a, **k: False  # las pruebas nunca leen el .env real
for _k, _v in {"NVIDIA_API_KEY": "nvapi-prueba", "SUPABASE_URL": "https://ejemplo.supabase.co",
               "SUPABASE_SERVICE_ROLE_KEY": "clave-prueba"}.items():
    os.environ.setdefault(_k, _v)  # llaves falsas: sin red ni llaves reales

import aprendizaje  # noqa: E402
import persistencia
import seguridad
import tono
from persistencia import Tabla
from test_seguridad import EMPRESA_A, EMPRESA_B, SupabaseFalso, crear_app


@contextmanager
def como(empresa):
    t = seguridad.EMPRESA_ACTUAL.set(empresa)
    try:
        yield
    finally:
        seguridad.EMPRESA_ACTUAL.reset(t)


SIN_SUPABASE = None  # get_sb que devuelve None: se usa el guardado local


class BaseLocal(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._carpeta = persistencia.CARPETA_LOCAL
        persistencia.CARPETA_LOCAL = self.dir
        persistencia._DETECCION.clear()
        persistencia._COLUMNA_OK.clear()
        aprendizaje._CACHE_CTX.clear()

    def tearDown(self):
        persistencia.CARPETA_LOCAL = self._carpeta
        persistencia._DETECCION.clear()
        persistencia._COLUMNA_OK.clear()
        shutil.rmtree(self.dir, ignore_errors=True)


class PruebasTablaPorEmpresa(BaseLocal):
    def test_cada_empresa_ve_solo_sus_filas(self):
        with como(EMPRESA_A):
            fila = Tabla(SIN_SUPABASE, "valoraciones").insertar({"agente": "financiero", "valor": -1})
        self.assertEqual(fila["empresa_rut"], EMPRESA_A)
        with como(EMPRESA_B):
            self.assertEqual(Tabla(SIN_SUPABASE, "valoraciones").listar(), [])
            Tabla(SIN_SUPABASE, "valoraciones").insertar({"agente": "financiero", "valor": 1})
        with como(EMPRESA_A):
            filas = Tabla(SIN_SUPABASE, "valoraciones").listar()
        self.assertEqual([f["valor"] for f in filas], [-1])

    def test_la_empresa_enviada_por_la_app_no_sirve_para_leer_otra(self):
        with como(EMPRESA_A):
            Tabla(SIN_SUPABASE, "lecciones").insertar({"agente": "legal", "texto": "Cita la norma", "estado": "aprobado"})
        with como(EMPRESA_B):
            self.assertEqual(Tabla(SIN_SUPABASE, "lecciones").listar(empresa_rut=EMPRESA_A), [])
            fila = Tabla(SIN_SUPABASE, "lecciones").insertar({"agente": "legal", "texto": "x", "empresa_rut": EMPRESA_A})
        self.assertEqual(fila["empresa_rut"], EMPRESA_B, "al insertar manda la empresa de la sesión")

    def test_no_se_puede_modificar_ni_borrar_lo_de_otra_empresa(self):
        with como(EMPRESA_A):
            fila = Tabla(SIN_SUPABASE, "lecciones").insertar({"agente": "legal", "texto": "A", "estado": "pendiente"})
        with como(EMPRESA_B):
            self.assertIsNone(Tabla(SIN_SUPABASE, "lecciones").actualizar(fila["id"], {"estado": "aprobado"}))
            self.assertFalse(Tabla(SIN_SUPABASE, "lecciones").borrar(fila["id"]))
            self.assertIsNone(Tabla(SIN_SUPABASE, "lecciones").obtener(fila["id"]))
        with como(EMPRESA_A):
            propia = Tabla(SIN_SUPABASE, "lecciones").obtener(fila["id"])
            self.assertEqual(propia["estado"], "pendiente")
            cambiada = Tabla(SIN_SUPABASE, "lecciones").actualizar(fila["id"], {"estado": "aprobado", "empresa_rut": EMPRESA_B})
        self.assertEqual(cambiada["empresa_rut"], EMPRESA_A, "la empresa de una fila no se puede cambiar")

    def test_sin_empresa_en_la_sesion_no_se_ve_nada(self):
        with como(EMPRESA_A):
            Tabla(SIN_SUPABASE, "valoraciones").insertar({"agente": "esg", "valor": 1})
        self.assertEqual(Tabla(SIN_SUPABASE, "valoraciones").listar(), [])


class PruebasAprendizajeYTono(BaseLocal):
    def test_resumen_de_valoraciones_por_empresa(self):
        with como(EMPRESA_A):
            for _ in range(3):
                aprendizaje.registrar_valoracion(SIN_SUPABASE, {"agente": "financiero", "valor": -1, "motivo": "otro",
                                                                "pregunta": "¿Margen?", "respuesta": "Secreto de A"})
        with como(EMPRESA_B):
            r = aprendizaje.resumen_valoraciones(SIN_SUPABASE)
        self.assertEqual(r["total"], 0)
        with como(EMPRESA_A):
            r = aprendizaje.resumen_valoraciones(SIN_SUPABASE)
        self.assertEqual(r["por_agente"]["financiero"]["negativas"], 3)

    def test_las_lecciones_de_una_empresa_no_se_aplican_en_otra(self):
        with como(EMPRESA_A):
            Tabla(SIN_SUPABASE, "lecciones").insertar({"agente": "financiero", "texto": "Compara con el presupuesto",
                                                       "estado": "aprobada"})
            self.assertEqual(len(aprendizaje.lecciones_activas(SIN_SUPABASE, "financiero")), 1)
        with como(EMPRESA_B):
            self.assertEqual(aprendizaje.lecciones_activas(SIN_SUPABASE, "financiero"), [])
            self.assertEqual(aprendizaje.listar_lecciones(SIN_SUPABASE), [])

    def test_perfil_de_tono_por_empresa_aunque_la_app_pida_otra(self):
        with como(EMPRESA_A):
            Tabla(SIN_SUPABASE, "perfiles_tono").insertar({"empresa": "principal", "version": 1, "estado": "aprobado",
                                                           "perfil": {"persona": "nosotros"}})
            self.assertIsNotNone(tono.perfil_aprobado(SIN_SUPABASE))
        with como(EMPRESA_B):
            self.assertIsNone(tono.perfil_actual(SIN_SUPABASE))
            self.assertIsNone(tono.perfil_actual(SIN_SUPABASE, EMPRESA_A), "pedir otra empresa no sirve")
            self.assertIsNone(tono.perfil_aprobado(SIN_SUPABASE, "principal"))


class ConsultaSinColumna:
    def __init__(self, registro):
        self.registro = registro

    def select(self, columnas="*"):
        self.columnas = columnas
        return self

    def limit(self, *_): return self
    def order(self, *_a, **_k): return self
    def eq(self, *_): return self

    def execute(self):
        if "empresa_rut" in str(self.columnas):
            raise Exception('column valoraciones.empresa_rut does not exist')
        return SimpleNamespace(data=[{"id": "1", "agente": "x", "valor": 1}])


class PruebasSinMigracion(unittest.TestCase):
    def test_sin_la_columna_avisa_y_sigue_funcionando(self):
        persistencia._DETECCION.clear()
        persistencia._COLUMNA_OK.clear()
        sb = SimpleNamespace(table=lambda n: ConsultaSinColumna([]))
        with como(EMPRESA_A), redirect_stdout(io.StringIO()) as salida:
            filas = Tabla(lambda: sb, "valoraciones").listar()
        self.assertEqual(len(filas), 1)
        self.assertIn("migracion_v12", salida.getvalue())
        persistencia._DETECCION.clear()
        persistencia._COLUMNA_OK.clear()


class PruebasListasDeDocumentos(unittest.TestCase):
    """Una lista JSON de documentos ("documentos": [...]) también se revisa contra la empresa."""

    @classmethod
    def setUpClass(cls):
        seguridad.propagar_contexto_en_hilos()

    def setUp(self):
        self.http = TestClient(crear_app(SupabaseFalso())[0])
        self.a = {"Authorization": "Bearer tok-a"}

    def test_lista_json_con_documento_ajeno_se_rechaza(self):
        r = self.http.post("/api/memoria/pdf", json={"documentos": ["doc-a", "doc-b"]}, headers=self.a)
        self.assertEqual(r.status_code, 404)
        r = self.http.post("/api/memoria/pdf", json={"docs": ["doc-b"]}, headers=self.a)
        self.assertEqual(r.status_code, 404)

    def test_lista_json_propia_pasa(self):
        r = self.http.post("/api/memoria/pdf", json={"documentos": ["doc-a"]}, headers=self.a)
        self.assertEqual(r.status_code, 200)

    def test_ids_de_texto_y_de_lista(self):
        self.assertEqual(seguridad._ids_de_texto(["doc-a", " doc-b ", None, ""]), ["doc-a", "doc-b"])
        self.assertEqual(seguridad._ids_de_texto("doc-a, doc-b"), ["doc-a", "doc-b"])


if __name__ == "__main__":
    unittest.main()
