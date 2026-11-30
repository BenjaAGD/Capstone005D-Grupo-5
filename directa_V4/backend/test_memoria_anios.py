# -*- coding: utf-8 -*-
"""Año de cada documento para la Memoria anual (memoria_pdf.agrupar_por_anio).
Supabase simulado: sin llaves ni red.
Ejecutar desde backend/:   python -m unittest test_memoria_anios -v
"""
import os
import unittest
from types import SimpleNamespace

import dotenv

dotenv.load_dotenv = lambda *a, **k: False  # las pruebas nunca leen el .env real
for _k, _v in {"NVIDIA_API_KEY": "nvapi-prueba", "SUPABASE_URL": "https://ejemplo.supabase.co",
               "SUPABASE_SERVICE_ROLE_KEY": "clave-prueba"}.items():
    os.environ.setdefault(_k, _v)

import memoria_pdf  # noqa: E402


class Consulta:
    def __init__(self, bd, tabla):
        self.bd, self.tabla, self.filtros = bd, tabla, []

    def select(self, *_a, **_k): return self
    def order(self, *_a, **_k): return self
    def limit(self, *_a): return self
    def eq(self, c, v): self.filtros.append((c, v)); return self

    def execute(self):
        self.bd.consultas.append(self.tabla)
        filas = [f for f in self.bd.filas[self.tabla] if all(f.get(c) == v for c, v in self.filtros)]
        return SimpleNamespace(data=filas)


class SupabaseFalso:
    def __init__(self):
        self.consultas = []
        self.filas = {
            "documentos": [
                {"id": "d1", "titulo": "Memoria_2024.pdf", "estado": "Listo"},
                {"id": "d2", "titulo": "documento_duoc.pdf", "estado": "Listo"},
                {"id": "d3", "titulo": "informe_sin_fecha.pdf", "estado": "Listo con errores"},
                {"id": "d4", "titulo": "en_proceso.pdf", "estado": "Analizando"},
            ],
            "document_chunks": [
                {"document_id": "d2", "page_number": 1,
                 "content": "Estados financieros al 31 de diciembre de 2025, comparados con 2024."},
                {"document_id": "d3", "page_number": 1, "content": "Texto sin ninguna fecha."},
            ],
        }

    def table(self, nombre):
        return Consulta(self, nombre)


class PruebasAnioDeDocumentos(unittest.TestCase):
    def setUp(self):
        memoria_pdf._ANIO_POR_TEXTO.clear()
        self.sb = SupabaseFalso()

    def test_el_anio_sale_del_nombre_o_del_texto(self):
        anios, sin_anio = memoria_pdf.agrupar_por_anio(self.sb)
        por_anio = {g["anio"]: [d["id"] for d in g["documentos"]] for g in anios}
        self.assertEqual(por_anio, {2025: ["d2"], 2024: ["d1"]},
                         "documento_duoc.pdf no tiene año en el nombre: se toma la fecha de corte del texto")
        self.assertEqual([d["id"] for d in sin_anio], ["d3"], "sin año en ningún lado: no se inventa")

    def test_los_que_no_estan_listos_no_entran(self):
        anios, sin_anio = memoria_pdf.agrupar_por_anio(self.sb)
        ids = [d["id"] for g in anios for d in g["documentos"]] + [d["id"] for d in sin_anio]
        self.assertNotIn("d4", ids)

    def test_el_texto_se_lee_una_sola_vez(self):
        memoria_pdf.agrupar_por_anio(self.sb)
        lecturas = self.sb.consultas.count("document_chunks")
        memoria_pdf.agrupar_por_anio(self.sb)
        self.assertEqual(self.sb.consultas.count("document_chunks"), lecturas, "la segunda vez usa la caché")

    def test_generar_sigue_recibiendo_la_lista_de_anios(self):
        self.assertEqual([g["anio"] for g in memoria_pdf.documentos_por_anio(self.sb)], [2025, 2024])


if __name__ == "__main__":
    unittest.main()
