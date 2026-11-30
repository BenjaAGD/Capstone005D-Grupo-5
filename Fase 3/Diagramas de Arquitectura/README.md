# Diagramas del sistema DIRECTA (Módulo de Gerente General)

Esta carpeta contiene los diagramas técnicos y funcionales de DIRECTA GG. En conjunto muestran cómo está organizado el sistema, dónde se ejecutan sus componentes, cómo se relacionan entre sí y cómo circula la información en sus principales operaciones.

Cada diagrama está en dos formatos con el mismo nombre:

- **`.png`**: imagen del diagrama.
- **`.drawio`**: versión editable, que se abre en [diagrams.net](https://app.diagrams.net).

## Componentes del sistema

- **App móvil:** Flutter (Android y web).
- **Backend:** FastAPI en Python, desplegado en Render.
- **Datos y cuentas:** Supabase (Auth, PostgreSQL con pgvector y Storage).
- **Inteligencia artificial:**
  - Google Gemini redacta el análisis de los 14 agentes y las respuestas.
  - Groq verifica las respuestas.
  - NVIDIA genera los embeddings para buscar en los documentos.

## Contenido

| Carpeta | Diagramas |
|---|---|
| 01. Casos de uso | Diagrama general · Informe, memoria y comparación · Preparar la sesión del directorio |
| 02. BPMN | Documento y análisis · Preparar la reunión · Informe del directorio · Memoria anual · Comparar con otro documento |
| 03. Diagramas de Actividades | Cargar e indexar · Análisis con 14 agentes · Chat con fuentes y verificación · Memoria anual · Preparar reunión |
| 04. Diagramas de Arquitectura | C4 contexto · C4 contenedores · C4 componentes del backend · Despliegue |
| 05. Diagramas de Clase | Modelo de dominio · App Flutter · Módulos del backend |
| 06. Diagramas de Secuencia | Consulta RAG · Carga e indexación · Análisis en 5 olas · Memoria anual · Preparar reunión |
| 07. Entidad-Relación | Modelo general · Documentos y análisis · Análisis multiagente · Valoraciones y aprendizaje · Perfil de tono · Login y perfil |
| 08. Modelo Físico BD | Tablas, columnas, restricciones, índices, seguridad y funciones |
| 09. Diagramas de Despliegue | Despliegue del MVP · Arquitectura de despliegue · Ambientes y publicación |
| 10. Flujo de Datos | Contexto · Nivel 1 · Subir, indexar y analizar · Consultar y módulos · Aprendizaje y perfil de tono |
| 11. Diagramas de Estado | Registro y sesión · Procesamiento de documento · Análisis multiagente · Capítulos, indicadores y acciones · Verificación, lecciones y tono |

Los diagramas de la metodología de trabajo del equipo están en la carpeta `Metodologia SCRUM`.
