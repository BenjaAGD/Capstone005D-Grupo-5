# -*- coding: utf-8 -*-
"""Pruebas de "Preparar mi reunión": respuestas sugeridas y severidad de cada pregunta.
La IA y la búsqueda son simuladas (sin llaves ni red).
Ejecutar desde backend/:   python -m unittest test_preparar -v
"""
import io
import json
import unittest
from contextlib import redirect_stdout

from test_analisis_documentos import _main_de_prueba


def items(n):
    return [{"id": f"a1b2c3d4e5f{i}", "agente": "financiero", "pregunta": f"¿Pregunta {i} sobre la deuda?"}
            for i in range(n)]


class PruebasRespuestasSugeridas(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = _main_de_prueba()

    def setUp(self):
        m = self.main
        self._originales = {k: getattr(m, k) for k in ("buscar_chunks", "ampliar_chunks", "completar_tablas", "llamar_llm_chat")}
        m.buscar_chunks = lambda doc, preg, match_count=8: [{"id": "c1", "page_number": 12, "content": "La deuda subió a $1.900 millones.", "similarity": .5}]
        m.ampliar_chunks = lambda doc, ch, preg, max_total=10: ch
        m.completar_tablas = lambda doc, ch, max_chars=None: ch
        self.llamados = []

    def tearDown(self):
        for k, v in self._originales.items():
            setattr(self.main, k, v)

    def ia(self, *respuestas):
        """Cada llamado a la IA devuelve la siguiente respuesta (texto o excepción)."""
        cola = list(respuestas)

        def llamar(sistema, usuario, **_):
            self.llamados.append(usuario)
            r = cola.pop(0) if cola else json.dumps({"respuestas": []})
            if isinstance(r, Exception):
                raise r
            return r if isinstance(r, str) else json.dumps(r)
        self.main.llamar_llm_chat = llamar

    def sugerir(self, lista):
        with redirect_stdout(io.StringIO()):
            return self.main._sugerir_respuestas("doc-1", lista)

    def test_con_las_claves_cortas_responde_todas(self):
        self.ia({"respuestas": [{"clave": f"P{i}", "respuesta": f"Respuesta {i} (pág. 12)", "falta": ""} for i in range(1, 5)]})
        r = self.sugerir(items(4))
        self.assertEqual(len(r), 4)
        self.assertEqual(r["a1b2c3d4e5f0"]["respuesta"], "Respuesta 1 (pág. 12)")
        self.assertEqual(r["a1b2c3d4e5f3"]["respuesta"], "Respuesta 4 (pág. 12)")
        self.assertIn("### P1", self.llamados[0])
        self.assertNotIn("a1b2c3d4e5f0", self.llamados[0], "la IA ya no tiene que copiar el id largo")

    def test_acepta_claves_escritas_de_otra_forma(self):
        self.ia({"respuestas": [{"id": "PREGUNTA P2", "respuesta": "Dos"}, {"clave": "p1", "respuesta": "Uno"},
                                {"id": "3", "respuesta": "Tres"}, {"id": "a1b2c3d4e5f3", "respuesta": "Cuatro"}]})
        r = self.sugerir(items(4))
        self.assertEqual({k: v["respuesta"] for k, v in r.items()},
                         {"a1b2c3d4e5f0": "Uno", "a1b2c3d4e5f1": "Dos", "a1b2c3d4e5f2": "Tres", "a1b2c3d4e5f3": "Cuatro"})

    def test_sin_claves_pero_en_orden_las_asigna_por_posicion(self):
        self.ia({"respuestas": [{"respuesta": "Primera"}, {"respuesta": "Segunda"}]})
        r = self.sugerir(items(2))
        self.assertEqual(r["a1b2c3d4e5f0"]["respuesta"], "Primera")
        self.assertEqual(r["a1b2c3d4e5f1"]["respuesta"], "Segunda")

    def test_las_que_faltan_se_reintentan(self):
        self.ia({"respuestas": [{"clave": "P1", "respuesta": "Uno"}, {"clave": "P3", "respuesta": "Tres"}]},
                {"respuestas": [{"clave": "P1", "respuesta": "Dos"}, {"clave": "P2", "respuesta": "Cuatro"}]})
        r = self.sugerir(items(4))
        self.assertEqual(len(r), 4)
        self.assertEqual(r["a1b2c3d4e5f1"]["respuesta"], "Dos")
        self.assertEqual(r["a1b2c3d4e5f3"]["respuesta"], "Cuatro")
        self.assertEqual(len(self.llamados), 2)

    def test_si_la_ia_falla_una_vez_se_recupera(self):
        self.ia(Exception("tiempo agotado"), {"respuestas": [{"clave": "P1", "respuesta": "Ahora sí"}]})
        r = self.sugerir(items(1))
        self.assertEqual(r["a1b2c3d4e5f0"]["respuesta"], "Ahora sí")

    def test_varios_lotes(self):
        self.ia(*[{"respuestas": [{"clave": f"P{i}", "respuesta": f"R{i}"} for i in range(1, 5)]} for _ in range(2)])
        r = self.sugerir(items(8))
        self.assertEqual(len(r), 8)
        self.assertEqual(len(self.llamados), 2, "dos lotes de 4, sin reintentos")

    def test_cada_respuesta_trae_verificacion(self):
        self.ia({"respuestas": [{"clave": "P1", "respuesta": "La deuda subió a $1.900 millones (pág. 12).", "falta": ""}]})
        r = self.sugerir(items(1))["a1b2c3d4e5f0"]
        self.assertIn("verificacion", r)
        self.assertTrue(r["verificacion"]["estado"])


class PruebasSeveridadDeLaPregunta(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = _main_de_prueba()

    def test_la_severidad_es_la_de_la_senal_de_la_pregunta(self):
        m = self.main
        analisis = {"financiero": {
            "resumen_ejecutivo": "Resumen",
            "senales": [{"titulo": "Deuda financiera neta en alza", "descripcion": "La deuda financiera neta subió 40%",
                         "severidad": "crítica"},
                        {"titulo": "Rotación de inventarios", "descripcion": "Inventarios lentos en bodega", "severidad": "media"}],
            "preguntas": ["¿Cómo financiaremos la deuda financiera neta?", "¿Qué haremos con los inventarios lentos de bodega?"],
        }, "auditoria": {
            "resumen_ejecutivo": "Resumen",
            "senales": [{"titulo": "Debilidad de control en compras", "descripcion": "Sin segregación de funciones",
                         "severidad": "alta"}],
            "preguntas": ["¿Quién es el auditor externo?"],
        }}
        original = m._obtener_todos_los_analisis
        m._obtener_todos_los_analisis = lambda doc: analisis
        try:
            elegidas, _ = m._items_preparacion("doc-1")
        finally:
            m._obtener_todos_los_analisis = original
        por_pregunta = {it["pregunta"]: it for it in elegidas}
        deuda = por_pregunta["¿Cómo financiaremos la deuda financiera neta?"]
        self.assertEqual((deuda["severidad"], deuda["relacion"]), ("crítica", "pregunta"))
        inventario = por_pregunta["¿Qué haremos con los inventarios lentos de bodega?"]
        self.assertEqual((inventario["severidad"], inventario["relacion"]), ("media", "pregunta"),
                         "antes mostraba 'crítica' (la peor señal del agente)")
        auditor = por_pregunta["¿Quién es el auditor externo?"]
        self.assertEqual(auditor["relacion"], "area", "sin señal propia: se marca como riesgo del área")


if __name__ == "__main__":
    unittest.main()
