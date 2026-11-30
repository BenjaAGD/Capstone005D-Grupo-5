# Calidad y trazabilidad de los 14 agentes (estado al 30 de noviembre de 2026)

Este documento describe **qué hace cada agente, con qué entradas, qué entrega y qué se valida hoy**.
Está hecho a partir del código (`backend/agentes.py`, `backend/main.py`, `backend/verificador.py`).

> **Importante:** no existe una certificación de calidad individual por agente. Lo que existe es un
> verificador común que revisa cifras, evidencia y período de las respuestas de **todos** los agentes,
> y un resumen de esa verificación por agente en cada análisis. La evaluación con un conjunto de
> preguntas por agente y los modelos reales está pendiente (ver al final).

## 1. Los 14 agentes

| Agente | Tipo | Ola | Responsabilidad |
|---|---|---|---|
| Financiero (FIN) | productor | 1 | Márgenes, liquidez, covenants y disciplina presupuestaria |
| Ciberseguridad (CYB) | productor | 1 | Postura de seguridad, incidentes, pentest y normativas |
| Auditoría (AUD) | productor | 2 | Hallazgos de auditoría, provisiones y debilidades de control |
| Legal (LEG) | productor | 2 | Contingencias legales, litigios y cumplimiento regulatorio |
| Asignación de Capital (CAP) | productor | 2 | CAPEX, retorno sobre capital y disciplina de inversión |
| Operaciones (OPS) | productor | 2 | Continuidad operativa, suministro y productividad |
| Comercial (COM) | productor | 3 | Pipeline de ventas, concentración de clientes y pricing |
| Recursos Humanos (HR) | productor | 3 | Rotación, clima laboral, sucesión y talento crítico |
| Tecnología (TEC) | productor | 3 | Deuda técnica, proyectos TI y obsolescencia |
| Compensación (CMP) | productor | 3 | Alineación de incentivos, metas ejecutivas y benchmarks |
| ESG (Sostenibilidad) | productor | 4 | Huella de carbono, normativas ambientales y riesgos climáticos |
| Stakeholders (STK) | productor | 4 | Reputación, comunidades, reguladores, medios y accionistas |
| Riesgos (RSK) | integrador | 5 | Cruza y correlaciona las señales de los otros agentes |
| Estrategia (EST) | integrador | 5 | Verifica la coherencia con el plan estratégico del directorio |

Cada agente tiene además 6 preguntas guía para el chat (2 de situación, 2 de profundización y 2 de directorio).

## 2. Entradas y salidas

**Entradas:**
- **Productores (olas 1 a 4):** los fragmentos del documento más relacionados con sus palabras clave
  (`seleccionar_chunks_para_grupo`), con las tablas en Markdown. Si no caben en un llamado, el documento
  se analiza por partes y se combina.
- **Integradores (ola 5):** lo mismo, más el resumen y las señales principales de las olas anteriores.
  No reciben las señales que el verificador marcó como contradichas o sin respaldo.

**Salidas del análisis** (JSON por agente): resumen ejecutivo, hallazgos, señales con severidad
(crítica, alta, media o baja), plazo y urgencia (desde esta versión), omisiones, preguntas probables del
directorio, recomendaciones y puntaje.

**Salidas del chat:** cuatro partes fijas (`FORMATO_RESPUESTA_GG`): hallazgo con cifra y página, lo que
preguntará el directorio, respuesta sugerida y qué falta.

## 3. Qué se valida hoy (y dónde)

| Criterio | Cómo se valida | Dónde | Alcance |
|---|---|---|---|
| Exactitud de cifras | Capa 1 (código): cada cifra, porcentaje y variación se busca en los fragmentos. Capa 2: un revisor con otra IA. | `verificador.capa1`, `verificar_respuesta`, `verificar_senales` | Chat, Preparar mi reunión y señales críticas y altas del análisis |
| Existencia de evidencia | Capa 1: páginas y citas literales. Capa 2: revisa afirmación por afirmación contra los fragmentos. | `verificador.py` | Igual que arriba |
| Coherencia del período | Capa 1: fecha de corte del documento y plazos. Capa 2: el revisor de período. | `verificador.py` | Igual que arriba |
| Consistencia de la respuesta | El puntaje se calcula desde las señales (`SCORE_DESDE_SENALES`). Las señales contradichas bajan a "baja" y no pasan a los integradores. | `main.py` | Análisis |
| Información faltante | Cada agente reporta omisiones. El chat dice "no consta" y Preparar mi reunión, qué dato falta. | Prompts y `_sugerir_respuestas` | Análisis, chat y Preparar |
| Manejo de errores | Un agente que falla queda en el diagnóstico del análisis y se puede reintentar. Las partes que fallan no botan el análisis. | `analisis_diagnosticos`, `/api/analisis-reintentar` | Análisis |

**Resultado por agente:** cada análisis guarda, por agente, cuántas señales se revisaron y su estado
(`verificador.resumen_por_agente`). Se ve en la app como el sello de cada señal.

## 4. Pruebas automáticas relacionadas

| Prueba | Qué cubre |
|---|---|
| `backend/test_preparar.py` | Respuestas sugeridas con IA simulada y capa 1 sobre cada respuesta |
| `backend/test_analisis_documentos.py` | Selección de fragmentos para el verificador, análisis por partes y combinación |
| `backend/test_riesgos.py` | Plazo solo con evidencia y urgencia por regla |
| `backend/test_ia_gemini.py` | Que los 14 agentes usan el proveedor central y que el verificador usa otra IA |

## 5. Pendiente

- Un conjunto de preguntas con respuesta esperada **por agente** y su evaluación con los modelos reales
  (exactitud de cifras, evidencia y período por agente). El conjunto y el evaluador mencionados en
  `docs/auditoria_agentes.md` (`backend/pruebas/`) no están incluidos en esta versión.
- Registrar en la base la tasa de señales verificadas, con reservas o contradichas por agente a lo
  largo del tiempo (hoy queda solo dentro de cada análisis).
- Detectar hechos duplicados entre agentes que comparten palabras clave (por ejemplo, RRHH y Stakeholders).
