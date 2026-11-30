# Matriz de cumplimiento — DIRECTA GG (entrega del 2 de diciembre de 2026)

Estados usados: **Implementado**, **Parcialmente implementado**, **No implementado**, **No verificable**.
"Probado" significa pruebas automáticas con Supabase, la IA o el sistema operativo **simulados**; donde
falta una prueba con el servicio real, se indica.

| Requerimiento | Estado | Evidencia | Observaciones |
|---|---|---|---|
| Cifrado y protección | Parcialmente implementado | HTTPS en producción (Render, TLS gestionado); APK release sin HTTP (`AndroidManifest.xml`); bucket privado; temporales borrados; README §7.1 | Cifrado en reposo: **No verificable** desde el código (Supabase declara AES-256). Cifrado de extremo a extremo: **No implementado**, porque impediría el análisis. |
| Pantalla Competencia | No implementado | Pantalla oculta (`mas_screen.dart`, `shell.dart`); README §11 | La comparación entre documentos cargados sigue en Dashboard → Comparar y aclara que no usa fuentes externas. |
| Notificaciones de riesgo | Implementado | `notificaciones.dart` (`mensajeRiesgos`), `MainActivity.kt` (canal "Alertas de riesgo"), 3 pruebas en `app_test.dart` | Probado con el canal de Android simulado; falta un teléfono real. Solo con la app abierta o en segundo plano. |
| Urgencia y plazo de riesgos | Implementado | Regla 8 del análisis, `_norm_plazo` y `urgencia_de` en `main.py`, `test_riesgos.py` (4), Resultados en la app | Solo en análisis nuevos; los anteriores muestran "No determinado". Probado con IA simulada. |
| Seguimiento de compromisos | Implementado | `/api/dashboard/{id}/acciones` (`dashboard.py`), `plan_acciones` (v12), Vencida en `dashboard_screen.dart`, `test_compromisos.py` (6) | Compartido por la empresa después de correr la v12; antes, en el teléfono. |
| Separación por empresa | Implementado (lógica) | `seguridad.py`, `persistencia.Tabla`, RLS v8/v12, `test_seguridad.py` (21) y `test_aislamiento.py` (11) | Requiere la v12 en Supabase para valoraciones, lecciones y tono. No hay una base por cliente. |
| Calidad de los 14 agentes | Parcialmente implementado | Verificador de 3 capas (`verificador.py`), `docs/calidad_agentes.md` | No hay evaluación individual por agente con los modelos reales. |
| Monitoreo de errores | Parcialmente implementado | Logs de Render; `registro.py` (`X-Request-ID`, errores 5xx sin datos sensibles); `test_registro.py` (5) | Sin Sentry ni alertas externas. |
| Pruebas de aplicación | Implementado | 117 pruebas del backend y 26 de la app (README §9); `flutter analyze` sin advertencias nuevas | No hay pruebas de punta a punta (Playwright) ni con servicios reales. |
| Design System | Parcialmente implementado | `docs/sistema_visual.md` (tokens y componentes reales) | No es un design system formal; se mantienen Material Icons. |
| Respuestas de Preparar mi reunión | Implementado | `_sugerir_respuestas` y `_responder_lote` (`main.py`), `test_preparar.py` (8) | Probado con IA simulada. |

## Migraciones que hay que correr en Supabase (en orden)

1. `migracion_v11_auditoria.sql`
2. `migracion_v12_empresa_y_compromisos.sql`

Ninguna de las dos se probó en un Postgres local en esta entrega, porque Docker no estaba disponible. La v10 sí se probó. Cada migración trae
consultas de revisión al final.

## Recomendaciones para la presentación

1. **Antes de la demo:** correr v11 y v12, desplegar el backend y abrir la app unos minutos antes (Render gratis se duerme).
2. **Mostrar la protección:** entrar con correo y contraseña, activar la huella en Ajustes, cerrar y abrir la app.
3. **Mostrar el análisis:** subir un documento con tablas y esperar la alerta de riesgos. Abrir los hallazgos con urgencia y
   plazo, y mostrar el sello del verificador.
4. **Mostrar el seguimiento:** Dashboard → Plan de acción, asignar responsable y fecha, y mostrar una tarea vencida.
5. **Mostrar Preparar mi reunión:** generar las respuestas sugeridas y abrir una para ver su fuente y verificación.
6. **Mostrar la seguridad:** con dos cuentas de empresas distintas, mostrar que una no ve los documentos, el aprendizaje ni el plan
   de la otra, y mostrar el registro de accesos (`auditoria_accesos` en Supabase).
7. **Ser explícitos con lo pendiente:** fuentes públicas de competencia, evaluación por agente, cifrado de extremo a extremo,
   base por cliente, Sentry y Playwright.
