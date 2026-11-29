# -*- coding: utf-8 -*-
"""Pruebas de la cadena de análisis: extracción completa con tablas, fragmentos que no parten
tablas, contexto sin recortes y análisis por partes. Sin llaves ni red: la IA es simulada.
Ejecutar desde backend/:   python -m unittest test_analisis_documentos -v
"""
import csv
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

import extraccion


def _main_de_prueba():
    """Importa main.py con llaves falsas y Gemini como proveedor (contexto grande)."""
    import dotenv
    dotenv.load_dotenv = lambda *a, **k: False  # no leer el .env real
    for k, v in {"SUPABASE_URL": "https://ejemplo.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "clave-prueba",
                 "NVIDIA_API_KEY": "nvapi-prueba", "GEMINI_API_KEY": "clave-prueba", "GROQ_API_KEY_1": "gsk-prueba",
                 "AI_PROVIDER": "gemini"}.items():
        os.environ[k] = v
    for k in ("CONTEXTO_MAX_CHARS", "ANALISIS_MAX_PARTES", "MAX_TOKENS_GRUPO"):
        os.environ.pop(k, None)
    for m in ("main", "ia_config"):
        sys.modules.pop(m, None)
    with redirect_stdout(io.StringIO()):
        import main
    return main


class PruebasExtraccion(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def ruta(self, nombre):
        return os.path.join(self.dir, nombre)

    def test_tabla_markdown_con_encabezado_y_titulo(self):
        md = extraccion.tabla_markdown([["Concepto", "2024", "2023"], ["Ingresos", 1200.0, "1.050"], ["", None, ""]],
                                       "Estado de resultados")
        self.assertEqual(md.splitlines(), [
            "Tabla: Estado de resultados",
            "| Concepto | 2024 | 2023 |",
            "| --- | --- | --- |",
            "| Ingresos | 1200 | 1.050 |",
        ])

    def test_pdf_tabla_con_lineas_en_markdown_y_en_su_lugar(self):
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
        ruta = self.ruta("memoria.pdf")
        est = getSampleStyleSheet()
        tabla = Table([["Concepto", "2024", "2023"], ["Ingresos", "1.200", "1.050"], ["EBITDA", "480", "419"]])
        tabla.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.8, colors.black)]))
        SimpleDocTemplate(ruta, pagesize=A4).build([
            Paragraph("La empresa creció en el ejercicio.", est["Normal"]),
            Paragraph("Estado de resultados consolidado", est["Heading2"]),
            tabla, Spacer(1, 12),
            Paragraph("Notas finales del ejercicio.", est["Normal"]),
        ])
        paginas = extraccion.mejorar_tablas_pdf(ruta, [("texto base sin tablas", 1)])
        texto = paginas[0][0]
        self.assertIn("Tabla: Estado de resultados consolidado", texto)
        self.assertIn("| Concepto | 2024 | 2023 |", texto)
        self.assertIn("| EBITDA | 480 | 419 |", texto)
        # Orden: texto de arriba, la tabla y el texto de abajo; las cifras no quedan sueltas en la prosa.
        self.assertLess(texto.index("creció"), texto.index("| Concepto"))
        self.assertLess(texto.index("| EBITDA"), texto.index("Notas finales"))
        prosa = [l for l in texto.splitlines() if not l.startswith("|")]
        self.assertFalse(any("1.050" in l for l in prosa))

    def test_pdf_sin_tablas_queda_igual(self):
        from reportlab.pdfgen import canvas
        ruta = self.ruta("carta.pdf")
        c = canvas.Canvas(ruta)
        c.drawString(72, 720, "Solo texto, sin tablas.")
        c.save()
        self.assertEqual(extraccion.mejorar_tablas_pdf(ruta, [("texto base", 1)]), [("texto base", 1)])

    def test_word_lee_las_tablas_en_su_lugar(self):
        import docx
        ruta = self.ruta("informe.docx")
        d = docx.Document()
        d.add_heading("Resultados", level=1)
        d.add_paragraph("Dotación al cierre:")
        t = d.add_table(rows=3, cols=2)
        for i, (a, b) in enumerate([("Área", "Personas"), ("Operaciones", "820"), ("Comercial", "140")]):
            t.cell(i, 0).text, t.cell(i, 1).text = a, b
        d.add_paragraph("Párrafo posterior a la tabla.")
        d.save(ruta)
        texto = "\n\n".join(t for t, _ in extraccion.extraer_docx(ruta))
        self.assertIn("## Resultados", texto)
        self.assertIn("Tabla: Dotación al cierre:", texto)
        self.assertIn("| Área | Personas |", texto)
        self.assertIn("| Operaciones | 820 |", texto)
        self.assertLess(texto.index("| Comercial | 140 |"), texto.index("Párrafo posterior"))

    def test_word_celdas_combinadas_no_se_repiten(self):
        import docx
        ruta = self.ruta("combinada.docx")
        d = docx.Document()
        t = d.add_table(rows=2, cols=3)
        t.cell(0, 0).merge(t.cell(0, 1)).text = "Indicador"
        t.cell(0, 2).text = "Valor"
        t.cell(1, 0).text, t.cell(1, 1).text, t.cell(1, 2).text = "Rotación", "anual", "18%"
        d.save(ruta)
        texto = extraccion.extraer_docx(ruta)[0][0]
        self.assertNotIn("Indicador | Indicador", texto)

    def test_excel_todas_las_hojas_con_encabezado_en_cada_bloque(self):
        import openpyxl
        ruta = self.ruta("datos.xlsx")
        wb = openpyxl.Workbook()
        h = wb.active
        h.title = "Ventas"
        h.append(["Mes", "Monto"])
        for i in range(200):
            h.append([f"M{i}", i * 10])
        wb.create_sheet("Costos").append(["Ítem", "Costo"])
        wb["Costos"].append(["Energía", 55])
        wb.save(ruta)
        bloques = [t for t, _ in extraccion.extraer_xlsx(ruta)]
        ventas = [b for b in bloques if "[Hoja: Ventas]" in b]
        self.assertEqual(len(ventas), 3)  # 200 filas en bloques de 80
        self.assertTrue(all("| Mes | Monto |" in b for b in ventas))
        self.assertIn("| M199 | 1990 |", ventas[-1])
        self.assertTrue(any("| Energía | 55 |" in b for b in bloques))

    def test_csv_con_punto_y_coma(self):
        ruta = self.ruta("kpi.csv")
        with open(ruta, "w", encoding="utf-8", newline="") as f:
            csv.writer(f, delimiter=";").writerows([["Indicador", "Meta", "Real"], ["Margen", "20%", "17%"]])
        texto = extraccion.extraer_csv(ruta)[0][0]
        self.assertIn("| Indicador | Meta | Real |", texto)
        self.assertIn("| Margen | 20% | 17% |", texto)

    def test_formato_antiguo_da_mensaje_claro(self):
        main = _main_de_prueba()
        with self.assertRaises(extraccion.FormatoNoSoportado) as e:
            main._extraer_texto_archivo(self.ruta("viejo.doc"), "viejo.doc")
        self.assertIn(".docx", str(e.exception))


class PruebasFragmentos(unittest.TestCase):
    def test_una_tabla_larga_se_parte_repitiendo_titulo_y_encabezado(self):
        filas = [["Cuenta", "Saldo"]] + [[f"Cuenta número {i}", f"{i * 1000}"] for i in range(300)]
        texto = "Introducción breve.\n\n" + extraccion.tabla_markdown(filas, "Balance general")
        frag = extraccion.dividir_en_fragmentos(texto)
        tablas = [f for f in frag if "| Cuenta | Saldo |" in f]
        self.assertGreater(len(tablas), 1)
        for f in tablas:
            self.assertTrue(f.startswith("Tabla: Balance general"))
            self.assertIn("| --- | --- |", f)
            self.assertLessEqual(len(f), extraccion.MAX_TABLA_FRAGMENTO + 200)
        # Ninguna fila se pierde.
        unido = "\n".join(tablas)
        self.assertTrue(all(f"| Cuenta número {i} |" in unido for i in range(300)))

    def test_texto_largo_con_solapamiento(self):
        texto = " ".join(f"palabra{i}" for i in range(2000))
        frag = extraccion.dividir_en_fragmentos(texto)
        self.assertGreater(len(frag), 3)
        self.assertTrue(all(len(f) <= extraccion.TAM_FRAGMENTO for f in frag))
        self.assertIn(frag[0].split()[-1], frag[1])  # el fin de uno aparece al inicio del siguiente


class PruebasAnalisis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = _main_de_prueba()

    def test_con_gemini_el_contexto_es_grande(self):
        m = self.main
        self.assertGreaterEqual(m.CONTEXTO_MAX_CHARS, 200000)
        self.assertGreater(m.MAX_TOKENS_GRUPO, 4500)
        self.assertGreater(m.ANALISIS_MAX_PARTES, 1)

    def test_el_contexto_no_recorta_los_fragmentos(self):
        largo = "x" * 3500
        ctx = self.main._construir_contexto_analisis([{"page_number": 4, "content": largo}])
        self.assertIn(largo, ctx)

    def test_las_tablas_no_se_borran_como_encabezado_repetido(self):
        fila = "| Concepto del estado de resultados | 2024 | 2023 |"
        paginas = [(f"{fila}\nTexto propio de la página {i}", i) for i in range(1, 21)]
        limpias = self.main._quitar_encabezados_repetidos(paginas)
        self.assertTrue(all(fila in t for t, _ in limpias))

    def test_partes_con_solapamiento(self):
        chunks = [{"page_number": i, "content": "a" * 984} for i in range(10)]  # 1000 de costo c/u
        partes = self.main._partes_con_solape(chunks, 3000, 1)
        self.assertGreater(len(partes), 1)
        self.assertEqual(partes[1][0], partes[0][-1])  # el último de una parte inicia la siguiente
        vistos = {c["page_number"] for p in partes for c in p}
        self.assertEqual(vistos, set(range(10)))  # no se pierde ningún fragmento

    def _analizar_con_ia_simulada(self, n_chunks, presupuesto):
        m = self.main
        llamados = []

        def ia(prompt_sistema, prompt_usuario, temperatura=0.1, max_tokens=0, json_mode=True):
            llamados.append(prompt_usuario)
            if prompt_usuario.startswith("["):  # combinación de las partes
                return json.dumps({"financiero": {"resumen_ejecutivo": "Final integrado con todas las partes.",
                                                  "hallazgos": [{"titulo": "A", "descripcion": "x"},
                                                                {"titulo": "B", "descripcion": "y"}],
                                                  "senales": [], "omisiones": [], "preguntas": [],
                                                  "recomendaciones": [], "score": 80}})
            parte = "B" if "PARTE 2" in prompt_usuario else "A"
            return json.dumps({"financiero": {"resumen_ejecutivo": f"Parte {parte}", "hallazgos": [
                {"titulo": parte, "descripcion": "dato"}], "senales": [], "omisiones": [], "preguntas": [],
                "recomendaciones": [], "score": 80}})

        chunks = [{"page_number": i + 1, "content": f"Ingresos de la página {i + 1}: " + "z" * 900}
                  for i in range(n_chunks)]
        originales = (m.seleccionar_chunks_para_grupo, m.llamar_llm_analisis, m._guardar_analisis,
                      m._verificar_senales_grupo, m.CONTEXTO_MAX_CHARS)
        m.seleccionar_chunks_para_grupo = lambda *a, **k: chunks
        m.llamar_llm_analisis = ia
        m._guardar_analisis = lambda *a, **k: None
        m._verificar_senales_grupo = lambda *a, **k: None
        m.CONTEXTO_MAX_CHARS = presupuesto
        try:
            with redirect_stdout(io.StringIO()):
                res, err = m._analizar_grupo("doc", ["financiero"], grupo={})
        finally:
            (m.seleccionar_chunks_para_grupo, m.llamar_llm_analisis, m._guardar_analisis,
             m._verificar_senales_grupo, m.CONTEXTO_MAX_CHARS) = originales
        return res, err, llamados

    def test_documento_que_cabe_va_en_un_solo_llamado(self):
        res, err, llamados = self._analizar_con_ia_simulada(5, 200000)
        self.assertIsNone(err)
        self.assertEqual(len(llamados), 1)
        self.assertIn("página 5", llamados[0])

    def test_documento_largo_se_analiza_por_partes_y_se_combina(self):
        res, err, llamados = self._analizar_con_ia_simulada(8, 4000)
        self.assertIsNone(err)
        self.assertGreater(len(llamados), 2)  # varias partes + la combinación
        self.assertTrue(any("PARTE 1 DE" in x for x in llamados))
        self.assertTrue(llamados[-1].startswith("["))
        self.assertEqual(res["financiero"]["resumen_ejecutivo"], "Final integrado con todas las partes.")
        # Todas las páginas llegaron a alguna parte.
        enviado = "\n".join(llamados[:-1])
        self.assertTrue(all(f"página {i}:" in enviado for i in range(1, 9)))

    def test_si_falla_la_combinacion_se_combina_por_codigo(self):
        parciales = [{"financiero": {"resumen_ejecutivo": "Uno.", "hallazgos": [{"titulo": "Deuda alta", "descripcion": "a"}],
                                     "senales": [], "omisiones": [], "preguntas": [], "recomendaciones": [], "score": 70}},
                     {"financiero": {"resumen_ejecutivo": "Dos.", "hallazgos": [{"titulo": "Deuda alta", "descripcion": "a"},
                                                                                {"titulo": "Caja baja", "descripcion": "b"}],
                                     "senales": [], "omisiones": [], "preguntas": [], "recomendaciones": [], "score": 60}}]
        r = self.main._combinar_parciales(parciales, ["financiero"])["financiero"]
        self.assertEqual([h["titulo"] for h in r["hallazgos"]], ["Deuda alta", "Caja baja"])
        self.assertEqual(r["resumen_ejecutivo"], "Uno. Dos.")
        self.assertEqual(r["score"], 60)

    def test_el_verificador_recibe_los_fragmentos_de_la_senal(self):
        chunks = [{"page_number": i, "content": f"Texto general {i}"} for i in range(1, 40)]
        chunks[20]["content"] = "La deuda financiera neta subió a 1.900 millones"
        resultados = {"financiero": {"senales": [{"titulo": "Deuda financiera neta", "severidad": "alta",
                                                  "descripcion": "Subió a 1.900 millones (pág. 21)"}]}}
        elegidos = self.main._fragmentos_para_verificar(resultados, chunks, maximo=5)
        self.assertEqual(len(elegidos), 5)
        self.assertIn(chunks[20], elegidos)

    def test_el_prompt_pide_analisis_completo_y_usar_tablas(self):
        p = self.main._construir_prompt_grupo(["financiero"])
        self.assertIn("TABLAS vienen en formato Markdown", p)
        self.assertIn("Sé COMPLETO", p)
        self.assertNotIn("3-5 líneas", p)


if __name__ == "__main__":
    unittest.main()
