# -*- coding: utf-8 -*-
"""Pruebas de la migración v10: tablas completas y búsqueda mixta (significado + palabras exactas).
Supabase y la IA son simulados: sin llaves ni red.
Ejecutar desde backend/:   python -m unittest test_tablas_y_busqueda -v
"""
import io
import unittest
from contextlib import redirect_stdout

import extraccion
from test_analisis_documentos import _main_de_prueba


def tabla_larga(filas=120):
    lineas = ["Resultados por sucursal", "Tabla: Ventas por sucursal 2025", "| Sucursal | Ventas | Margen |",
              "| --- | --- | --- |"]
    lineas += [f"| Sucursal {i} | ${i * 10}.000 | {i % 30}% |" for i in range(1, filas + 1)]
    return "\n".join(lineas) + "\n\nTexto después de la tabla."


class Consulta:
    """Imita la cadena supabase.table(...).select(...).eq(...).in_(...).limit(...).execute()."""

    def __init__(self, bd, nombre):
        self.bd, self.nombre, self.filtros = bd, nombre, []

    def select(self, *_a, **_k):
        return self

    def eq(self, campo, valor):
        self.filtros.append(lambda f: f.get(campo) == valor)
        return self

    def in_(self, campo, valores):
        self.filtros.append(lambda f: f.get(campo) in valores)
        return self

    def limit(self, _n):
        return self

    def insert(self, filas):
        self.bd.insertados.setdefault(self.nombre, []).extend(filas)
        return self

    def delete(self):
        self.bd.borrados.append(self.nombre)
        return self

    def execute(self):
        if self.nombre in self.bd.fallan:
            raise Exception('relation "public.document_tablas" does not exist')
        datos = [f for f in self.bd.tablas.get(self.nombre, []) if all(p(f) for p in self.filtros)]
        return type("R", (), {"data": datos})()


class SupabaseFalso:
    def __init__(self, tablas=None, rpc=None, fallan=()):
        self.tablas, self.respuestas_rpc, self.fallan = tablas or {}, rpc or {}, set(fallan)
        self.insertados, self.borrados, self.llamados_rpc = {}, [], []

    def table(self, nombre):
        return Consulta(self, nombre)

    def rpc(self, nombre, params):
        self.llamados_rpc.append((nombre, params))
        bd = self

        class R:
            def execute(self_):
                if nombre in bd.fallan:
                    raise Exception("Could not find the function public.buscar_chunks_texto")
                return type("R", (), {"data": [dict(x) for x in bd.respuestas_rpc.get(nombre, [])]})()
        return R()


class PruebasTablasDeTexto(unittest.TestCase):
    def test_la_tabla_partida_se_reconoce_entera(self):
        texto = tabla_larga()
        trozos = [f for f in extraccion.dividir_en_fragmentos(texto) if extraccion.es_fragmento_de_tabla(f)]
        self.assertGreater(len(trozos), 1, "la tabla larga se parte en la búsqueda")
        tablas = extraccion.tablas_de_texto(texto)
        self.assertEqual(len(tablas), 1)
        t = tablas[0]
        self.assertEqual(t["titulo"], "Ventas por sucursal 2025")
        self.assertEqual(t["encabezado"], ["Sucursal", "Ventas", "Margen"])
        self.assertEqual(len(t["filas"]), 120)
        self.assertEqual(t["filas"][0], ["Sucursal 1", "$10.000", "1%"])
        self.assertIn("| Sucursal 120 |", t["markdown"])
        for trozo in trozos:
            self.assertIs(extraccion.tabla_de_fragmento(trozo, tablas), t)

    def test_un_texto_sin_tablas_no_tiene_tablas(self):
        self.assertEqual(extraccion.tablas_de_texto("Solo texto corrido.\nOtra línea."), [])
        self.assertFalse(extraccion.es_fragmento_de_tabla("Solo texto"))
        self.assertIsNone(extraccion.tabla_de_fragmento("Solo texto", [{"markdown": "| a | b |"}]))

    def test_no_confunde_dos_tablas_de_la_misma_pagina(self):
        texto = ("Tabla: A\n| Año | Ventas |\n| --- | --- |\n| 2025 | 10 |\n\nTexto\n\n"
                 "Tabla: B\n| Año | Costos |\n| --- | --- |\n| 2025 | 10 |")
        a, b = extraccion.tablas_de_texto(texto)
        self.assertIs(extraccion.tabla_de_fragmento("Tabla: B\n| Año | Costos |\n| --- | --- |\n| 2025 | 10 |", [a, b]), b)


class PruebasBusquedaYTablas(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = _main_de_prueba()

    def setUp(self):
        m = self.main
        self._supabase_original = m.supabase
        self._embedding_original = m.generar_embedding_pregunta
        m.generar_embedding_pregunta = lambda _p: [0.0] * 4
        m._V10_APAGADO_HASTA.update({"tablas": 0.0, "texto": 0.0})

    def tearDown(self):
        self.main.supabase = self._supabase_original
        self.main.generar_embedding_pregunta = self._embedding_original
        self.main._V10_APAGADO_HASTA.update({"tablas": 0.0, "texto": 0.0})

    def test_combinar_sube_lo_que_encuentran_ambas_busquedas(self):
        significado = [{"id": "a", "content": "A", "similarity": 0.9}, {"id": "b", "content": "B", "similarity": 0.8},
                       {"id": "c", "content": "C", "similarity": 0.7}]
        texto = [{"id": "d", "content": "EBITDA 2025", "rango": 0.5}, {"id": "b", "content": "B", "rango": 0.4}]
        r = self.main.combinar_busquedas(significado, texto, 4)
        self.assertEqual([x["id"] for x in r][:1], ["b"])
        self.assertIn("d", [x["id"] for x in r], "lo que solo encuentra la búsqueda por palabras también entra")
        self.assertTrue(all(isinstance(x["similarity"], float) and "rango" not in x for x in r))
        self.assertEqual(len(r), 4)

    def test_buscar_chunks_usa_las_dos_busquedas(self):
        m = self.main
        m.supabase = SupabaseFalso(rpc={
            "match_document_chunks": [{"id": "a", "content": "Resultado general", "page_number": 3, "similarity": 0.6}],
            "buscar_chunks_texto": [{"id": "x", "content": "EBITDA 2025: $1.450 millones", "page_number": 9, "rango": 0.3}],
        })
        r = m.buscar_chunks("doc-1", "¿Cuál fue el EBITDA 2025?")
        self.assertEqual({c["id"] for c in r}, {"a", "x"})
        nombre, params = m.supabase.llamados_rpc[1]
        self.assertEqual(nombre, "buscar_chunks_texto")
        self.assertEqual(params["p_document_id"], "doc-1")

    def test_sin_la_migracion_la_busqueda_sigue_como_antes(self):
        m = self.main
        m.supabase = SupabaseFalso(rpc={"match_document_chunks": [{"id": "a", "content": "A", "page_number": 1,
                                                                    "similarity": 0.6}]},
                                   fallan={"buscar_chunks_texto"})
        with redirect_stdout(io.StringIO()):
            r = m.buscar_chunks("doc-1", "ventas")
        self.assertEqual([c["id"] for c in r], ["a"])
        self.assertFalse(m._v10_activo("texto"), "se apaga un rato para no repetir el error en cada pregunta")
        m.buscar_chunks("doc-1", "ventas")
        self.assertEqual(len([n for n, _ in m.supabase.llamados_rpc if n == "buscar_chunks_texto"]), 1)

    def test_completar_tablas_reemplaza_los_trozos_por_la_tabla_entera(self):
        m = self.main
        texto = tabla_larga(120)
        tabla = extraccion.tablas_de_texto(texto)[0]
        trozos = [f for f in extraccion.dividir_en_fragmentos(texto) if extraccion.es_fragmento_de_tabla(f)]
        m.supabase = SupabaseFalso(tablas={"document_tablas": [
            {"id": "t1", "document_id": "doc-1", "page_number": 4, "titulo": tabla["titulo"], "markdown": tabla["markdown"]},
        ]})
        chunks = [{"id": "1", "content": "Texto suelto", "page_number": 2},
                  {"id": "2", "content": trozos[1], "page_number": 4},
                  {"id": "3", "content": trozos[0], "page_number": 4}]
        r = m.completar_tablas("doc-1", chunks, max_chars=20000)
        self.assertEqual(len(r), 2, "los dos trozos de la misma tabla quedan como una sola tabla completa")
        self.assertEqual(r[0]["content"], "Texto suelto")
        self.assertEqual(r[1]["content"], tabla["markdown"])
        self.assertTrue(r[1]["tabla_completa"])
        self.assertEqual(r[1]["page_number"], 4)
        # Una tabla más larga que el máximo no se agrega: quedan los trozos.
        self.assertEqual(m.completar_tablas("doc-1", chunks, max_chars=100), chunks)

    def test_completar_tablas_sin_la_migracion_no_cambia_nada(self):
        m = self.main
        m.supabase = SupabaseFalso(fallan={"document_tablas"})
        chunks = [{"id": "1", "content": "| a | b |\n| --- | --- |\n| 1 | 2 |", "page_number": 1}]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(m.completar_tablas("doc-1", chunks), chunks)

    def test_al_subir_se_guardan_las_tablas_completas(self):
        m = self.main
        m.supabase = SupabaseFalso()
        with redirect_stdout(io.StringIO()):
            n = m.guardar_tablas_documento("doc-1", [(tabla_larga(10), 4), ("Página sin tablas", 5)])
        self.assertEqual(n, 1)
        self.assertEqual(m.supabase.borrados, ["document_tablas"], "una nueva subida no duplica las tablas")
        fila = m.supabase.insertados["document_tablas"][0]
        self.assertEqual(fila["document_id"], "doc-1")
        self.assertEqual(fila["page_number"], 4)
        self.assertEqual(fila["titulo"], "Ventas por sucursal 2025")
        self.assertEqual(len(fila["filas"]), 10)
        self.assertTrue(fila["markdown"].startswith("Tabla: Ventas por sucursal 2025"))

    def test_sin_la_migracion_el_documento_se_procesa_igual(self):
        m = self.main
        m.supabase = SupabaseFalso(fallan={"document_tablas"})
        with redirect_stdout(io.StringIO()):
            self.assertEqual(m.guardar_tablas_documento("doc-1", [(tabla_larga(10), 4)]), 0)


class PruebasVerificadorConTablas(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _main_de_prueba()  # carga ia_config con llaves de prueba antes que el verificador
        global verificador
        import verificador

    def test_la_tabla_completa_tiene_mas_espacio_y_el_total_no_crece(self):
        tabla = {"page_number": 4, "content": "| x |\n" * 1500, "tabla_completa": True}  # 9000 caracteres
        textos = [{"page_number": i, "content": "t" * 5000} for i in range(1, 20)]
        salida = verificador._formatear_fragmentos([tabla] + textos)
        bloques = salida.split("\n\n[F")
        self.assertEqual(len(bloques[0].split("\n", 1)[1]), verificador.MAX_CHARS_TABLA)
        self.assertLessEqual(len(salida), verificador.MAX_CHARS_TOTAL + 40 * verificador.MAX_FRAGMENTOS)
        self.assertTrue(salida.startswith("[F1 · Página 4]"))
        self.assertIn("[F2 · Página 1]", salida, "la numeración sigue el orden original")

    def test_los_fragmentos_de_texto_siguen_igual(self):
        salida = verificador._formatear_fragmentos([{"page_number": 1, "content": "a" * 5000}])
        self.assertEqual(len(salida.split("\n", 1)[1]), verificador.MAX_CHARS_FRAGMENTO)


if __name__ == "__main__":
    unittest.main()
