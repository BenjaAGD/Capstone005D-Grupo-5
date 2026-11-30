# -*- coding: utf-8 -*-
"""Clasificación de riesgos: plazo (solo con evidencia del documento) y urgencia (severidad × plazo).
Ejecutar desde backend/:   python -m unittest test_riesgos -v
"""
import unittest

from test_analisis_documentos import _main_de_prueba


class PruebasPlazoYUrgencia(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = _main_de_prueba()

    def test_sin_evidencia_el_plazo_no_se_inventa(self):
        m = self.main
        self.assertEqual(m._norm_plazo("corto", ""), "no_determinado")
        self.assertEqual(m._norm_plazo("inmediato", None), "no_determinado")
        self.assertEqual(m._norm_plazo("algo raro", "vence en 2027 (pág. 3)"), "no_determinado")
        self.assertEqual(m._norm_plazo("Corto plazo", "vence en junio de 2027 (pág. 14)"), "corto")
        self.assertEqual(m._norm_plazo("inmediato", "ya está vencido (pág. 2)"), "inmediato")
        self.assertEqual(m._norm_plazo("mediano", "hasta 2030 (pág. 9)"), "mediano")

    def test_regla_de_urgencia(self):
        u = self.main.urgencia_de
        self.assertEqual(u("crítica", "inmediato"), "inmediata")
        self.assertEqual(u("alta", "corto"), "alta")
        self.assertEqual(u("media", "corto"), "moderada")
        self.assertEqual(u("baja", "mediano"), "baja")
        self.assertEqual(u("crítica", "no_determinado"), "no_determinada", "sin plazo no se deduce de la severidad")

    def test_el_analisis_guarda_plazo_y_urgencia(self):
        r = self.main._normalizar_resultado_analisis({"resumen_ejecutivo": "x", "senales": [
            {"titulo": "Crédito sindicado", "descripcion": "d", "severidad": "alta", "plazo": "corto",
             "plazo_evidencia": "vence en junio de 2027 (pág. 14)"},
            {"titulo": "Litigio", "descripcion": "d", "severidad": "crítica", "plazo": "inmediato", "plazo_evidencia": ""},
            {"titulo": "Señal antigua", "descripcion": "d", "severidad": "media"},
        ]})
        por_titulo = {s["titulo"]: s for s in r["senales"]}
        credito = por_titulo["Crédito sindicado"]
        self.assertEqual((credito["plazo"], credito["urgencia"]), ("corto", "alta"))
        self.assertIn("junio de 2027", credito["plazo_evidencia"])
        litigio = por_titulo["Litigio"]
        self.assertEqual((litigio["plazo"], litigio["urgencia"]), ("no_determinado", "no_determinada"))
        self.assertEqual(litigio["plazo_evidencia"], "")
        self.assertEqual(por_titulo["Señal antigua"]["urgencia"], "no_determinada")

    def test_el_prompt_pide_plazo_solo_con_evidencia(self):
        p = self.main._construir_prompt_grupo(["financiero"])
        self.assertIn("NO inventes ni estimes plazos", p)
        self.assertIn('"plazo": "inmediato|corto|mediano|no_determinado"', p)


if __name__ == "__main__":
    unittest.main()
