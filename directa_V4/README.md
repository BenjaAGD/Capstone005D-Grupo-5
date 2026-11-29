# DIRECTA · Módulo Gerencia General

Proyecto completo del MVP: **backend FastAPI** (el que ya existía), **app Flutter** (móvil y web) y **Docker**.

```
directa/
├── backend/                  MVP FastAPI (main.py v2.9 + dashboard, memoria, indicadores, guía)
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── .env.example          copia a .env y pon tus llaves (Supabase, Gemini, NVIDIA, Groq)
│   ├── base_de_datos.sql     todas las tablas y la función de búsqueda para Supabase (instalación desde cero)
│   ├── verificador.py        revisa cada respuesta en 3 capas (código, otro modelo, corrección)
│   ├── aprendizaje.py        valoraciones 👍/👎 y lecciones por agente (con aprobación y prueba)
│   ├── tono.py               perfil de tono de la memoria, aprendido de memorias anteriores
│   ├── memoria_pdf.py        borrador completo de la memoria en PDF (portada, carta, capítulos)
│   ├── graficos.py           gráficos de los PDF (matplotlib)
│   ├── persistencia.py       guarda en Supabase; si falta la tabla, en un archivo local
│   ├── pruebas/              conjunto de prueba (memoria CSAV 2024) y evaluador del verificador
│   ├── web/                  páginas web del MVP, con HTML, CSS y JavaScript separados
│   │   ├── index.html        panel principal (se abre con ?api=URL-del-backend)
│   │   ├── dashboard.html    ┐
│   │   ├── memoria.html      ├ el backend las sirve en /dashboard.html, /memoria.html, /indicadores.html
│   │   ├── indicadores.html  ┘
│   │   ├── css/              base-modulos.css (común a los 3 módulos) + un .css por página
│   │   └── js/               tema.js (tema claro/oscuro) + un .js por página
├── docs/auditoria_agentes.md  revisión de los 14 agentes y resultados del verificador
├── app/                      App Flutter "DIRECTA GG" (Android, iOS y web)
│   ├── Dockerfile            versión web servida con nginx
│   └── nginx.conf.template   reenvía /api/ al backend
├── docker-compose.yml        backend + app web
├── render.yaml               publicar el backend en Render (Docker, gratis)
└── codemagic.yaml            compilar el APK en la nube (Codemagic)
```

## 1. Levantar todo con Docker

Requisito: Docker Desktop.

Necesitas tus llaves de Supabase y de la IA:
```bash
cp backend/.env.example backend/.env     # y complétalo
docker compose up --build
```

- App web: <http://localhost:8080>
- Backend: <http://localhost:8000> (documentación automática en <http://localhost:8000/docs>)

La primera construcción de la app web tarda unos minutos porque descarga Flutter.

## 2. La app móvil

Hecha en Flutter con las mismas pantallas del `index.html` del MVP:

| Pestaña / menú | Qué hace | Endpoints |
|---|---|---|
| Inicio | Estado del documento, acción principal, atajos y pasos de preparación | `/api/documentos`, `/api/analisis-completos/{id}` |
| Documentos | Subir PDF/Word/Excel con progreso, activar, eliminar | `/api/subir-informe/`, `/api/progreso/{id}`, `DELETE /api/documentos/{id}` |
| Preguntar | Chat con los 14 agentes en streaming, **sello de verificación**, fuentes, 👍/👎, **ruta de preguntas guía** por agente | `/api/consultar-stream/`, `/api/verificar/`, `/api/ruta-preguntas/{id}/{agente}`, `/api/valoraciones` |
| Resultados | Puntaje global, señales (con marca si el verificador las revisó), omisiones, preguntas, por agente | `/api/analisis-completos/{id}`, `/api/verificar-analisis/{id}` |
| Más → Preparar mi reunión | Preguntas probables del directorio por severidad, con respuesta sugerida revisada | `/api/preparar-reunion/{id}`, `/api/preparar-reunion/{id}/respuestas` |
| Más → Informe IA | Elegir contenidos y descargar el PDF | `/api/informe/` |
| Más → Dashboard | Gráficos, semáforo, señales, plan de acción, Excel, comparación | `/api/dashboard/…` |
| Más → Memoria Anual | Pestañas **Borrador en un paso** (PDF completo con gráficos), **Capítulos** NCG 461 y **Perfil de tono** | `/api/memoria/…`, `/api/memoria/borrador`, `/api/memoria/perfil-tono` |
| Más → Indicadores | KPI/KRI sugeridos y propios, soluciones con IA, PDF, copia | `/api/indicadores/…` |
| Más → Aprendizaje de los agentes | Resumen de valoraciones y lecciones: aprobar, rechazar, editar, probar, revertir | `/api/valoraciones/resumen`, `/api/lecciones…` |
| Asistente (botón flotante) | Pestañas "Preguntar al documento" y "Ayuda de la app", con sugerencias según la pantalla | `/api/consultar/`, `/api/guia/preguntar` |
| Más → Ajustes | Cuenta (nombre, contraseña, cerrar sesión), tema y tamaño de letra | Supabase Auth |

Lo que en el MVP se guardaba en el navegador (chat, ítems del informe, plan de acción, notas de la memoria, indicadores propios) aquí se guarda en el teléfono.

**Probarla en un emulador o teléfono** (requiere Flutter instalado):
```bash
cd app
flutter pub get
flutter run
```
La dirección del backend se elige al compilar con `--dart-define=API_BASE_URL=…` (la app no la muestra):
- emulador Android con Docker en el mismo computador: `flutter run --dart-define=API_BASE_URL=http://10.0.2.2:8000`
- teléfono real en la misma WiFi: `flutter run --dart-define=API_BASE_URL=http://IP-de-tu-computador:8000`

**Compilar el instalador de Android (APK)**:
```bash
cd app
flutter build apk --release --dart-define=API_BASE_URL=https://tu-backend
# queda en app/build/app/outputs/flutter-apk/app-release.apk
```
El APK queda firmado con la llave de pruebas de Flutter: sirve para instalarlo y repartirlo a testers. Para Google Play hay que crear una llave propia (`keystore`).

**Pruebas automáticas**: `cd app && flutter test` (usan respuestas reales grabadas del backend).

## 3. Funciones nuevas del backend (versión 3)

### 3.1 Antes de usarlas: tablas de la base de datos
`backend/base_de_datos.sql` ya incluye las tablas `valoraciones`, `lecciones`, `perfiles_tono` y
`analisis_diagnosticos`, y la columna `orden` de `document_chunks`.

> **Ojo:** `base_de_datos.sql` empieza borrando todas las tablas. Úsalo solo en una instalación desde cero.

Si esas tablas no existen, la app funciona igual, pero valoraciones, lecciones y perfil de tono se guardan en
`backend/datos_locales/` (un archivo del servidor). En Render ese archivo se borra en cada reinicio o despliegue.
`GET /api/estado` (solo para el equipo técnico) muestra dónde se está guardando.

### 3.1b Seguridad de sesión y datos (migración v8)
- **Sesión obligatoria:** todas las rutas `/api/*` exigen el token de Supabase (`Authorization: Bearer`). Sin él responden 401. Solo `/` (el ping de la app) queda abierta.
- **Documentos con dueño:** cada documento guarda la empresa que lo subió (`documentos.empresa_rut`). Una persona solo ve, consulta y borra los de su empresa; si pide uno ajeno, el servidor responde "no encontrado".
- **La empresa de la cuenta** sale de `app_metadata.rut_empresa`, que la persona no puede editar (la copia un trigger al crear la cuenta).
- **Tablas cerradas:** `migracion_v8_seguridad.sql` quita las políticas abiertas. La app no lee tablas directo; solo el backend, con la clave de servicio.

**Orden para desplegar (importante):**
1. En Render → Environment agrega `SUPABASE_SERVICE_ROLE_KEY` (Supabase → Project Settings → API → `service_role`). Nunca la pongas en la app ni en GitHub.
2. Despliega el backend nuevo.
3. Recién entonces pega `backend/migracion_v8_seguridad.sql` en el SQL Editor de Supabase y revisa los 3 resultados finales (0 políticas abiertas; todas las cuentas y documentos con empresa).
4. Después pega `backend/migracion_v9_perfiles.sql`: crea la tabla `perfiles` con el RUT único, hace que una cuenta sin confirmar (de más de 24 horas) ya no bloquee el RUT y elimina la tabla `usuarios`, que no se usaba.
5. Por último pega `backend/migracion_v10_tablas_y_busqueda.sql`: guarda cada tabla completa y agrega la búsqueda por palabras exactas. Si no se corre, el backend funciona igual que antes (solo búsqueda por significado).

**En la app:** se entra solo con correo y contraseña (no hay PIN ni huella), el respaldo automático de Android está desactivado y la app nunca muestra datos técnicos: los errores se ven como mensajes simples ("No pudimos conectar. Intenta nuevamente en unos segundos.") y el detalle queda en los registros del backend. La insignia del perfil dice "RUT válido": solo comprueba el dígito verificador, no que el RUT sea de esa persona.

Pruebas del backend (sin llaves): `cd backend && python -m unittest test_seguridad test_ia_gemini test_analisis_documentos test_tablas_y_busqueda -v`.

### 3.1b Proveedor de IA y análisis completo
Los 14 agentes, el chat y el verificador pasan por `ia_config.py`. **Gemini es el proveedor principal** si existe `GEMINI_API_KEY`; si no, se usa Groq.

| Variable | Por defecto | Para qué |
|---|---|---|
| `AI_PROVIDER` | `gemini` | `gemini` o `groq` |
| `GEMINI_API_KEY` | — | Llave de Google AI Studio (solo en `backend/.env` o en Render, nunca en el código) |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Modelo de Gemini |
| `GEMINI_THINKING_LEVEL` | `medium` | Razonamiento: `low`, `medium` o `high` |
| `GEMINI_RESERVA_RAZONAMIENTO` | `8192` | Tokens extra para el razonamiento, para que no se coma la respuesta |
| `NVIDIA_API_KEY` | — | Obligatoria: embeddings de los documentos |
| `GROQ_API_KEY_1` | — | Respaldo y verificador cuando Gemini redacta |

**Análisis sin cortes:** el documento se lee completo (PDF con tablas detectadas por `pdfplumber`, Word en orden con sus tablas, Excel por hojas con encabezados y CSV). Cada tabla se guarda en Markdown con su título y nunca se mezcla con el texto. Si lo relevante no cabe en un llamado, se analiza por partes con solape y se combina. Los límites (`CONTEXTO_MAX_CHARS`, `MAX_TOKENS_GRUPO`, `ANALISIS_MAX_PARTES`, `MAX_TOKENS_CHAT`) se ajustan solos según el proveedor y se pueden cambiar por variable. Si una respuesta se corta por límite, el registro muestra `finish=length` o `MAX_TOKENS`. Los documentos subidos antes de este cambio hay que volver a subirlos.

**Respuestas más precisas (migración v10):**
- **Búsqueda mixta:** el chat, el verificador y Preparar mi reunión combinan la búsqueda por significado con una búsqueda por palabras exactas (cifras, años, siglas, nombres; sin importar tildes). Funciona también con los documentos ya subidos.
- **Tablas completas:** al subir un documento, cada tabla se guarda entera en `document_tablas`. Si la búsqueda encuentra un trozo de una tabla, la IA recibe la tabla completa con su título y encabezado (hasta `MAX_CHARS_TABLA_COMPLETA`: 12.000 caracteres con Gemini, 4.000 con Groq). El verificador le da hasta `VERIFICADOR_MAX_CHARS_TABLA` (6.000) sin pasar su total de siempre. Para los documentos ya subidos hay que volver a subirlos.

### 3.2 Verificación de respuestas
Cada respuesta del chat y cada señal alta o crítica del análisis pasa por tres capas:
1. **Código** (sin IA): cada cifra, porcentaje, variación, página, cita y plazo se busca en el documento.
2. **Verificador**: otro modelo (si Gemini redactó, revisa Groq; si Groq redactó, revisa NVIDIA) revisa afirmación por afirmación: cifras, evidencia y período.
3. **Corrección**: si algo no está respaldado, el redactor corrige una vez y se guarda el texto original.

El resultado es un sello: **Verificada**, **Con reservas** o **No verificable**. Las señales contradichas bajan a severidad baja (se conserva la original) y no entran a los resúmenes.

| Variable (opcional) | Por defecto | Para qué |
|---|---|---|
| `VERIFICAR_CHAT` | `1` | `0` desactiva la verificación del chat |
| `VERIFICAR_ANALISIS` | `1` | `0` desactiva la revisión de señales del análisis |
| `VERIFICADOR_PROVEEDOR` | `auto` | `auto` usa el proveedor distinto al que redactó; o `gemini` / `groq` / `nvidia` |
| `VERIFICADOR_SUBAGENTES` | `unificado` | `separado` revisa cifras, evidencia y período en tres llamadas (más preciso, más lento) |

Si el otro proveedor no está disponible (sin llave o sin respuesta), revisa el mismo modelo que redactó y el detalle del sello lo avisa.

### 3.3 Aprendizaje y tono
- **Valoraciones y lecciones**: con 3 o más 👎 de un agente se pueden generar lecciones. Cada lección queda *pendiente* hasta que la apruebas; antes puedes **probarla** (compara respuestas con y sin la lección usando la capa 1). Máximo 5 activas por agente; se pueden revertir. Las lecciones no pueden contener cifras ni copiar respuestas.
- **Perfil de tono**: el Redactor lee memorias anteriores ya subidas y propone un perfil (persona, formalidad, largo, vocabulario, cómo presenta las cifras y los cierres). Lo editas y apruebas; desde ahí los borradores de capítulos lo usan. Cada borrador avisa si trae cifras de otro año.

### 3.4 Pruebas del verificador
```bash
cd backend
python pruebas/evaluar.py                      # capa 1 sobre 36 respuestas correctas y 15 errores sembrados
python pruebas/evaluar.py --con-ia             # agrega la capa 2 (necesita llaves)
python pruebas/evaluar.py --linea-base --api https://tu-backend --doc csav2024=ID-del-documento
```
Los resultados quedan en `backend/pruebas/resultados/`. La revisión de los agentes está en `docs/auditoria_agentes.md`.

## 4. Publicar (el "Vercel" de cada parte)

Vercel solo aloja sitios web. Una app móvil necesita **dos cosas**: un lugar donde el backend esté en internet y una forma de entregar el instalador.

### 4.1 Backend en internet → Render (recomendado)
La app instalada en un teléfono no puede usar `localhost`: necesita el backend publicado.
**Render** funciona como Vercel pero para contenedores Docker: conectas GitHub y publica solo.

1. Sube esta carpeta a GitHub (sin `backend/.env`).
2. render.com → **New → Blueprint** → elige el repositorio. Usa el `render.yaml` incluido.
3. Queda en una dirección como `https://directa-backend.onrender.com`.
4. Compila la app con esa dirección: `flutter build apk --release --dart-define=API_BASE_URL=https://directa-backend.onrender.com` (Codemagic ya lo hace con `codemagic.yaml`).

Plan gratuito: 750 horas al mes; el servicio se "duerme" tras 15 minutos sin uso y tarda cerca de 1 minuto en despertar (abre la dirección un rato antes de presentar). Completa las llaves en Render → tu servicio → **Environment** (las mismas de `backend/.env.example`).

### 4.2 Instalador de la app → Codemagic + Firebase App Distribution
| Plataforma | Para qué | Costo |
|---|---|---|
| **Codemagic** | Compila el APK (y el iOS) en la nube desde GitHub en cada push. Es lo más parecido a Vercel para apps. Ya está el `codemagic.yaml`. | Gratis: 500 min/mes en macOS M2, 1 compilación a la vez |
| **Firebase App Distribution** | Reparte el APK a testers (profesor, cliente) por correo; instalan con un enlace. | Gratis |
| **BetaDrop / Diawi** | Subes el APK y te da un enlace de descarga al instante. | Planes gratis con límites (enlaces que vencen, pocos testers) |
| **Appetize.io** | Corre la app en el navegador (emulador online), útil para una presentación. | Gratis: 30 min/mes |
| **Google Play (prueba interna)** / **TestFlight** | Publicación oficial en las tiendas. | Play: pago único · Apple: suscripción anual |

Recomendación: **Render** para el backend, **Codemagic** para compilar y **Firebase App Distribution** para entregar el APK.

## 5. Notas importantes

- **Seguridad**: el backend del MVP no tiene login, CORS está abierto y las políticas de Supabase son `using (true)`. Sirve para demostrar, no para datos reales en internet. Si alguna llave quedó expuesta en un `.env` compartido, cámbiala.
- El servidor necesita las variables de `backend/.env.example`.
- **Páginas web**: las páginas del MVP muestran el sello de verificación en el chat; las funciones nuevas (preparar reunión, valoraciones, lecciones, perfil de tono, borrador PDF) están solo en la app.
- **Archivos de las páginas web**: los estilos van en `backend/web/css/` y la lógica en `backend/web/js/`; el HTML solo tiene la estructura. Si cambias un `.css` o `.js`, cambia también el número `?v=` de su `<link>` o `<script>` en el HTML (cualquier valor nuevo) para que el navegador no use la versión anterior guardada.
