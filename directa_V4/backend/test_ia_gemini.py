# -*- coding: utf-8 -*-
"""Pruebas del proveedor Gemini de ia_config.py con un servidor falso (sin llaves reales ni red).
Ejecutar desde backend/:   python -m unittest test_ia_gemini -v
"""
import importlib
import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace


def cargar_ia(**env):
    """Importa ia_config con variables de entorno de prueba (las llaves son falsas)."""
    base = {"NVIDIA_API_KEY": "nvapi-prueba", "GEMINI_API_KEY": "clave-prueba", "GROQ_API_KEY_1": "gsk-prueba"}
    base.update(env)
    for k in ("AI_PROVIDER", "LLM_PRIMARY", "GEMINI_MODEL", "GEMINI_THINKING_LEVEL", "GEMINI_RESERVA_RAZONAMIENTO",
              "GROQ_API_KEY_1", "GEMINI_API_KEY"):
        os.environ.pop(k, None)
    for k, v in base.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    import dotenv
    dotenv.load_dotenv = lambda *a, **k: False  # no leer el .env real
    sys.modules.pop("ia_config", None)
    with redirect_stdout(io.StringIO()):
        return importlib.import_module("ia_config")


class SesionFalsa:
    def __init__(self, respuestas):
        self.respuestas = list(respuestas)
        self.pedidos = []

    def post(self, url, headers=None, json=None, timeout=None):
        self.pedidos.append({"url": url, "headers": headers, "json": json})
        estado, cuerpo = self.respuestas.pop(0)
        return SimpleNamespace(status_code=estado, json=lambda: cuerpo, text=str(cuerpo), headers={})


def respuesta_gemini(texto, fin="STOP", con_razonamiento=True):
    partes = ([{"text": "pensando en el balance...", "thought": True}] if con_razonamiento else []) + [{"text": texto}]
    return {"candidates": [{"content": {"parts": partes}, "finishReason": fin}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 20, "thoughtsTokenCount": 50}}


class PruebasGemini(unittest.TestCase):
    def test_gemini_es_el_principal_si_hay_clave(self):
        ia = cargar_ia()
        self.assertEqual(ia.AI_PROVIDER, "gemini")
        self.assertEqual(ia.GEMINI_MODEL, "gemini-3.8-flash")

    def test_selector_para_volver_a_groq(self):
        ia = cargar_ia(AI_PROVIDER="groq")
        self.assertEqual(ia.AI_PROVIDER, "groq")

    def test_sin_clave_de_gemini_usa_groq(self):
        ia = cargar_ia(AI_PROVIDER="gemini", GEMINI_API_KEY=None)
        self.assertEqual(ia.AI_PROVIDER, "groq")

    def test_modelo_configurable(self):
        ia = cargar_ia(GEMINI_MODEL="gemini-4-hydrogen")
        self.assertEqual(ia.GEMINI_MODEL, "gemini-4-hydrogen")

    def test_pide_razonamiento_y_reserva_tokens_y_ignora_el_razonamiento(self):
        ia = cargar_ia()
        ia._session = SesionFalsa([(200, respuesta_gemini('{"ok": true}'))])
        with redirect_stdout(io.StringIO()):
            texto = ia._llamar_gemini("sistema", "usuario", 0.1, 4000, True)
        self.assertEqual(texto, '{"ok": true}')  # sin el texto de razonamiento
        cfg = ia._session.pedidos[0]["json"]["generationConfig"]
        self.assertEqual(cfg["maxOutputTokens"], 4000 + ia.GEMINI_RESERVA_RAZONAMIENTO)
        self.assertEqual(cfg["thinkingConfig"], {"thinkingLevel": "medium"})
        self.assertEqual(cfg["responseMimeType"], "application/json")
        self.assertIn("gemini-3.8-flash:generateContent", ia._session.pedidos[0]["url"])
        self.assertEqual(ia._session.pedidos[0]["headers"]["x-goog-api-key"], "clave-prueba")

    def test_registra_cuando_la_respuesta_se_corta(self):
        ia = cargar_ia()
        ia._session = SesionFalsa([(200, respuesta_gemini("texto parcial", fin="MAX_TOKENS"))])
        salida = io.StringIO()
        with redirect_stdout(salida):
            ia._llamar_gemini("s", "u", 0.1, 500, False)
        self.assertIn("MAX_TOKENS", salida.getvalue())
        self.assertIn("AVISO", salida.getvalue())

    def test_si_no_acepta_razonamiento_reintenta_sin_el(self):
        ia = cargar_ia()
        ia._session = SesionFalsa([(400, {"error": {"message": "Unknown field thinkingConfig"}}),
                                   (200, respuesta_gemini("hola", con_razonamiento=False))])
        with redirect_stdout(io.StringIO()):
            self.assertEqual(ia._llamar_gemini("s", "u", 0.1, 500, False), "hola")
        self.assertNotIn("thinkingConfig", ia._session.pedidos[1]["json"]["generationConfig"])

    def test_el_limite_no_pasa_el_maximo_del_modelo(self):
        ia = cargar_ia()
        ia._session = SesionFalsa([(200, respuesta_gemini("x"))])
        with redirect_stdout(io.StringIO()):
            ia._llamar_gemini("s", "u", 0.1, 200000, False)
        self.assertEqual(ia._session.pedidos[0]["json"]["generationConfig"]["maxOutputTokens"], ia.GEMINI_MAX_SALIDA)

    def test_el_verificador_usa_otra_ia(self):
        ia = cargar_ia()
        self.assertEqual(ia.proveedor_verificador(), "groq")
        ia2 = cargar_ia(GROQ_API_KEY_1=None)
        self.assertEqual(ia2.proveedor_verificador(), "nvidia")

    def test_los_agentes_pasan_por_el_proveedor_central(self):
        ia = cargar_ia()
        llamados = []
        ia._llamar_gemini = lambda *a: (llamados.append("gemini") or '{"financiero": {}}')
        ia._llamar_groq = lambda *a: (llamados.append("groq") or '{}')
        with redirect_stdout(io.StringIO()):
            ia.llamar_llm_analisis("s", "u", max_tokens=100, json_mode=True)
        self.assertEqual(llamados, ["gemini"])


if __name__ == "__main__":
    unittest.main()
