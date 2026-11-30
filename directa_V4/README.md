# DIRECTA GG · Módulo Gerencia General (versión 4)

App para que el Gerente General prepare el directorio con sus documentos (memoria anual, estados
financieros, informes): **14 agentes de IA** analizan el documento, un **verificador** revisa las
respuestas contra el texto y la app arma dashboard, informe, indicadores y borrador de memoria.

Este README describe lo que está en el repositorio y se comprobó con pruebas. La matriz de cumplimiento está en [`docs/matriz_cumplimiento.md`](docs/matriz_cumplimiento.md). Lo que falta está en
[11. Limitaciones y pendientes](#11-limitaciones-y-pendientes).

## 1. Arquitectura

```
 App Flutter (Android · web)                 Backend FastAPI (Render, Docker)              Supabase
 ───────────────────────────                 ────────────────────────────────              ────────
 Login, registro y recuperación  ── Auth ───────────────────────────────────────────────▶ Auth (correo + contraseña)
 Huella / bloqueo del teléfono (opcional, local)
 Pantallas  ── HTTPS + Authorization: Bearer <token> ──▶  seguridad.py (middleware)
                                                          · valida la sesión y la empresa
                                                          · documentos solo de la propia empresa
                                                          · registra los accesos (auditoría)
                                                          main.py + módulos ── clave de servicio ─▶ Postgres (+ pgvector)
                                                          ia_config.py ──▶ Gemini (principal)            Storage (PDF originales)
                                                                       ──▶ Groq (respaldo y verificador)
                                                                       ──▶ NVIDIA (embeddings)
```

- La app **no lee tablas de Supabase directamente**: solo usa Supabase Auth. Todos los datos pasan por el backend.
- El backend usa la **clave de servicio** de Supabase (solo en el servidor) y filtra todo por la empresa de la cuenta.

## 2. Tecnologías

| Parte | Tecnología |
|---|---|
| App | Flutter 3.50 (Dart ^3.13), Provider, `supabase_flutter` 2.18, `local_auth` 3.0, `http`, `pdfx` |
| Backend | Python 3.12, FastAPI, Uvicorn, `supabase` (Python), LangChain (lectura y división de texto), `pdfplumber`, `python-docx`, `openpyxl`, `xhtml2pdf`, `matplotlib` |
| Base de datos | Supabase: Postgres con `pgvector`, Auth y Storage |
| IA | Gemini (`gemini-3.8-flash` por defecto), Groq, NVIDIA (embeddings) |
| Despliegue | Docker, Render (backend), nginx (versión web), Codemagic (APK) |

## 3. Estructura de carpetas

```
directa_V4/
├── app/                         App Flutter "DIRECTA GG" (Android y web)
│   ├── lib/core/                API, sesión, mensajes, huella (desbloqueo.dart), tema
│   ├── lib/screens/             pantallas (login, registro, inicio, análisis, dashboard, memoria…)
│   ├── lib/state/app_state.dart estado de la app
│   ├── lib/widgets/             componentes comunes, asistente, verificación
│   ├── test/                    pruebas (app_test.dart + respuestas grabadas del backend)
│   ├── android/                 proyecto Android (minSdk 23, FlutterFragmentActivity)
│   ├── Dockerfile               versión web servida con nginx
│   └── nginx.conf.template      reenvía /api/ al backend (mismo dominio)
├── backend/                     FastAPI
│   ├── main.py                  rutas principales, carga y análisis de documentos, chat, informe
│   ├── seguridad.py             sesión obligatoria, documentos por empresa y auditoría de accesos
│   ├── ia_config.py             proveedor de IA (Gemini / Groq / NVIDIA) y límites
│   ├── agentes.py               los 14 agentes y sus preguntas guía
│   ├── extraccion.py            lectura completa de PDF, Word, Excel y CSV, con tablas en Markdown
│   ├── verificador.py           revisión de respuestas en 3 capas
│   ├── dashboard.py · memoria.py · memoria_pdf.py · indicadores.py · tono.py · aprendizaje.py · guia.py · lectura.py
│   ├── base_de_datos.sql        tablas desde cero (¡borra todo!) · migracion_v6 … v11 (ver 4.2)
│   ├── test_*.py                pruebas del backend (sin llaves ni red)
│   ├── requirements.txt · Dockerfile · .env.example
├── supabase/                    plantillas de correo (confirmar cuenta, cambiar contraseña)
├── docs/auditoria_agentes.md    revisión de los 14 agentes
├── .env.example                 variables para compilar la versión web con Docker
├── docker-compose.yml           backend + versión web
├── render.yaml                  backend en Render
└── codemagic.yaml               compilar el APK en la nube
```

## 4. Instalación y ejecución

### 4.1 Variables de entorno

Nunca subas archivos `.env` a GitHub (están en `.gitignore`). Usa los ejemplos `backend/.env.example` y `.env.example`.

**`backend/.env`** (servidor; en Render van en *Environment*):

| Variable | Obligatoria | Para qué |
|---|---|---|
| `SUPABASE_URL` | sí | Dirección del proyecto Supabase |
| `SUPABASE_SERVICE_ROLE_KEY` | sí | Clave de servicio. **Solo en el servidor**, nunca en la app |
| `AI_PROVIDER` | no (`gemini`) | `gemini` o `groq` |
| `GEMINI_API_KEY` | sí, con Gemini | Llave de Google AI Studio |
| `NVIDIA_API_KEY` | sí | Embeddings (búsqueda dentro de los documentos) |
| `GROQ_API_KEY_1` | recomendada | Respaldo y verificador cuando Gemini redacta |
| `GEMINI_MODEL`, `GEMINI_THINKING_LEVEL`, `GEMINI_RESERVA_RAZONAMIENTO` | no | Ajustes de Gemini |
| `CONTEXTO_MAX_CHARS`, `MAX_TOKENS_GRUPO`, `ANALISIS_MAX_PARTES`, `MAX_TOKENS_CHAT`, `MAX_CHARS_TABLA_COMPLETA` | no | Límites del análisis (se ajustan solos según el proveedor) |
| `VERIFICAR_CHAT`, `VERIFICAR_ANALISIS`, `VERIFICADOR_PROVEEDOR`, `VERIFICADOR_SUBAGENTES` | no | Verificador (ver 8.3) |
| `CORS_ORIGINS` | no | Dominios web que llaman directo al backend, separados por coma |
| `CORS_PERMITIR_LOCALHOST` | no (`1`) | Permite `http://localhost:<puerto>` (para `flutter run -d chrome`) |
| `AUDITORIA_ACCESOS` | no (`1`) | `0` desactiva el registro de accesos |

No dejes líneas vacías como `GEMINI_MODEL=`: si no usas una variable, bórrala.

**`.env` de la raíz** (solo para compilar la versión web con Docker): `SUPABASE_PUBLIC_URL` y
`SUPABASE_PUBLIC_KEY` (la clave *publishable*/anon, que sí puede ir en la app).

### 4.2 Base de datos (Supabase → SQL Editor)

- Instalación **desde cero**: `backend/base_de_datos.sql` (empieza **borrando todas las tablas**) y luego las migraciones.
- Proyecto existente: solo las migraciones que falten, **en este orden**. Todas se pueden correr más de una vez.

| Migración | Qué hace |
|---|---|
| `migracion_v6_storage_documentos.sql` | Guarda el PDF original para el lector (no borrar: sin él se pierde el visor de PDF) |
| `migracion_v7_empresas_y_registro.sql` | Empresas autorizadas y control del registro |
| `migracion_v8_seguridad.sql` | Quita las políticas abiertas y deja las tablas solo para el backend. **Antes de correrla**, agrega `SUPABASE_SERVICE_ROLE_KEY` en Render y despliega el backend |
| `migracion_v9_perfiles.sql` | Perfiles con RUT único |
| `migracion_v10_tablas_y_busqueda.sql` | Tablas completas (`document_tablas`) y búsqueda por palabras exactas |
| `migracion_v11_auditoria.sql` | Registro de accesos a documentos (`auditoria_accesos`) |
| `migracion_v12_empresa_y_compromisos.sql` | Valoraciones, lecciones y perfil de tono **separados por empresa**, y plan de acción compartido (`plan_acciones`) |
| `migracion_v13_documentos_por_cuenta.sql` | Asigna dueño a los documentos antiguos (desde el registro de accesos). Desde esta versión **cada documento es privado de la cuenta que lo subió** |

Cada migración termina con consultas de revisión. Por ejemplo, la v8 debe mostrar 0 políticas abiertas.
Sin la v10, la v11 o la v12, el backend sigue funcionando y lo avisa en el registro. **Sin la v12, el aprendizaje y el perfil de tono no quedan separados por empresa**, así que es la más importante si hay más de una empresa.

### 4.3 Con Docker (backend + versión web)

```bash
cp backend/.env.example backend/.env     # y complétalo
cp .env.example .env                     # SUPABASE_PUBLIC_URL y SUPABASE_PUBLIC_KEY
docker compose up --build
```
- Backend local: <http://localhost:8000> (documentación en <http://localhost:8000/docs>)
- Versión web: <http://localhost:8081>. nginx reenvía `/api` al backend de `BACKEND_URL` en `docker-compose.yml`,
  que hoy apunta al de Render. Para usar el backend local, cámbialo a `http://backend:8000`.

### 4.4 Backend sin Docker

```bash
cd backend
python -m venv .venv && .venv/Scripts/activate      # en Linux/Mac: source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload --port 8000
```

### 4.5 App Flutter

La app necesita tres valores al compilar (no se cambian dentro de la app):

```bash
cd app
flutter pub get
flutter run --dart-define=SUPABASE_PUBLIC_URL=https://xxxx.supabase.co \
            --dart-define=SUPABASE_PUBLIC_KEY=<clave publishable> \
            --dart-define=API_BASE_URL=https://capstone005d-grupo-5.onrender.com
```
- Sin `API_BASE_URL`, se usa `https://capstone005d-grupo-5.onrender.com` (`lib/core/config.dart`).
- Emulador Android con el backend local: `API_BASE_URL=http://10.0.2.2:8000`. Teléfono en la misma WiFi: `http://IP-del-computador:8000`.
- También se puede usar `--dart-define-from-file=valores.json`. Ese archivo queda fuera del repositorio.

**APK de Android:**
```bash
flutter build apk --release --dart-define=SUPABASE_PUBLIC_URL=... --dart-define=SUPABASE_PUBLIC_KEY=... --dart-define=API_BASE_URL=...
# queda en app/build/app/outputs/flutter-apk/app-release.apk
```
El APK queda firmado con la llave de pruebas de Flutter: sirve para testers, no para Google Play, que necesita un `keystore` propio.

## 5. Funciones de la app

| Pantalla | Qué hace | Endpoints |
|---|---|---|
| Inicio | Estado del documento, acción principal y atajos | `/api/documentos`, `/api/analisis-completos/{id}` |
| Documentos | Subir PDF, Word (.docx), Excel (.xlsx) o CSV con progreso; activar; eliminar | `/api/subir-informe/`, `/api/progreso/{id}`, `DELETE /api/documentos/{id}` |
| Análisis | Hallazgos, señales y chat con los 14 agentes (streaming, sello de verificación, fuentes, 👍/👎, preguntas guía) | `/api/consultar-stream/`, `/api/verificar/`, `/api/ruta-preguntas/{id}/{agente}`, `/api/valoraciones` |
| Preparar mi reunión | Preguntas probables del directorio con respuesta sugerida revisada | `/api/preparar-reunion/{id}`, `…/respuestas` |
| Informe IA | Elegir contenidos y descargar el PDF | `/api/informe/` |
| Dashboard | Gráficos, semáforo, señales, Excel, **comparar con otro documento cargado** y **plan de acción** (responsable, fecha límite y estado Pendiente / En curso / Completada / Vencida, compartido por la empresa) | `/api/dashboard/…`, `/api/dashboard/{id}/acciones`, `/api/dashboard-comparar/{a}/{b}` |
| Memoria Anual | Borrador en un paso (PDF), capítulos NCG 461 y perfil de tono | `/api/memoria/…` |
| Indicadores | KPI/KRI sugeridos y propios, PDF | `/api/indicadores/…` |
| Aprendizaje de los agentes | Valoraciones y lecciones: aprobar, rechazar, probar, revertir | `/api/valoraciones/resumen`, `/api/lecciones…` |
| Asistente (botón flotante) | Preguntar al documento y ayuda de la app | `/api/consultar/`, `/api/guia/preguntar` |
| Ajustes | Cuenta (nombre, contraseña, cerrar sesión), **seguridad (huella)**, tema y tamaño de letra | Supabase Auth |

El chat, los ítems del informe y los indicadores propios se guardan en el teléfono, separados por cuenta. El plan de acción se guarda para la empresa (v12) y, sin conexión, en el teléfono.

**Riesgos de cada señal:** severidad (crítica, alta, media, baja), **plazo** (inmediato, corto, mediano) solo si el documento indica una fecha o un término explícito, con la frase y la página, y **urgencia**, que el código calcula con una regla fija: severidad × plazo (crítica o alta e inmediato → inmediata; crítica o alta y corto → alta; media y corto → moderada; …). Sin plazo explícito, ambos dicen "No determinado": no se inventan.

**Notificaciones (Android):** progreso de la carga y el análisis, y al terminar una **alerta de riesgos** ("Análisis completado: Informe Q3. Se detectaron 3 señales críticas y 2 altas que requieren revisión."), una sola vez por documento y solo si hay señales críticas o altas. Tocarla abre los hallazgos del análisis. Se envían mientras la app está abierta o en segundo plano (no hay notificaciones push desde el servidor).

## 6. Autenticación

- **Correo y contraseña con Supabase Auth.** El registro pide nombre, RUT, correo y contraseña; la empresa, su RUT
  y el cargo se completan solos y no se pueden editar. La cuenta queda activa después de **confirmar el correo**.
  La recuperación de contraseña se hace con un enlace al correo.
- **La empresa de la cuenta** está en `app_metadata.rut_empresa`, que la persona no puede editar (la copia un
  trigger al crear la cuenta) y debe estar activa en `empresas_autorizadas`.
- **Cada petición** al backend lleva el token de la sesión (`Authorization: Bearer`). Sin token, con un token
  vencido o con el correo sin confirmar, el backend responde 401 o 403 y la app vuelve al login.
- **Huella, rostro o bloqueo del teléfono (opcional).** Se activa en *Ajustes → Seguridad* después de iniciar sesión, y
  hay que confirmarla una vez para activarla.
  - **Cuándo se pide:** al abrir la app con una sesión guardada y al volver después de 5 minutos en segundo plano.
    No se pide justo después de entrar con la contraseña ni al cambiar de pantalla.
  - **Si falla:** se puede reintentar o entrar con el correo y la contraseña (se cierra la sesión).
  - **Teléfono sin huella:** acepta el PIN o patrón del teléfono. Si el teléfono no tiene ningún bloqueo de
    pantalla, la opción no se puede activar; y si se quitó después de activarla, la app pide la contraseña y apaga la opción.
  - **Qué guarda:** nada sensible. No guarda contraseñas, PIN ni datos biométricos; el sistema operativo
    verifica a la persona y la app solo recuerda si la opción está activa en esa cuenta.
  - No existe en la versión web.

## 7. Seguridad

- **Sesión obligatoria:** todas las rutas `/api/*` exigen el token. Solo `/` (el ping) queda abierta.
- **Separación entre empresas:** cada documento guarda su empresa (`documentos.empresa_rut`).
  - El middleware de `seguridad.py` revisa todo documento mencionado en la ruta, la consulta o el cuerpo.
    Si es de otra empresa, responde 404 "no encontrado".
  - **Cada documento es privado de la cuenta que lo subió** (`documentos.subido_por`): otra cuenta, aunque sea de la misma
    empresa, no lo ve en el listado y recibe 404 si lo pide. Los documentos antiguos sin dueño siguen visibles para su
    empresa hasta asignarles uno (`migracion_v13_documentos_por_cuenta.sql`).
  - El aprendizaje (👍/👎, lecciones) y el perfil de tono siguen siendo de la empresa, no de cada cuenta.
- **Tablas cerradas (RLS):** `base_de_datos.sql` crea políticas abiertas (`using (true)`) para instalar desde cero.
  `migracion_v8_seguridad.sql` las **elimina** y quita los permisos de `anon` y `authenticated`, de modo que solo el
  backend (`service_role`) accede a las tablas. Las tablas nuevas (`document_tablas`, `auditoria_accesos`) nacen cerradas.
- **Auditoría de accesos** (`migracion_v11_auditoria.sql`, tabla `auditoria_accesos`):
  - **Qué se registra:** cada acceso a un documento: usuario, empresa, documento, acción (ver, consultar, subir,
    descargar, analizar, eliminar…), método, ruta, resultado (permitido / denegado / error), código HTTP y fecha.
    Incluye los rechazos por otra empresa y los intentos sin sesión.
  - **Qué no se registra:** tokens, contraseñas, preguntas ni contenido. Tampoco el sondeo del avance
    (`/api/progreso`) ni las imágenes de cada página del visor. Un mismo acceso repetido dentro de 60 segundos
    se guarda una vez.
  - **Nadie puede modificar los registros:** solo el backend inserta y lee, y un trigger impide modificar, borrar o
    vaciar el registro, incluso con la clave de servicio.
  - **Consulta:** `GET /api/auditoria?document_id=…&limite=50` devuelve solo los registros de la empresa de quien consulta.
- **CORS** (`main.py`): solo los dominios de `CORS_ORIGINS` y, para desarrollo, `localhost`/`127.0.0.1` en cualquier puerto
  (`CORS_PERMITIR_LOCALHOST=0` lo apaga). No permite credenciales (la sesión va en el encabezado, no en cookies),
  solo admite GET, POST, PUT, PATCH y DELETE, y solo los encabezados `Authorization` y `Content-Type`.
  La app de Android no envía `Origin` y la versión web de Docker llega por nginx en el mismo dominio, así que ninguna
  de las dos depende de CORS.
- **Secretos:** la clave de servicio y las llaves de IA solo viven en el servidor. La app lleva únicamente la clave
  *publishable* de Supabase. El respaldo automático de Android está desactivado (`allowBackup=false`).
- **Mensajes:** la app nunca muestra excepciones, URLs ni nombres de modelos. El detalle queda en los registros del backend.
- **Aprendizaje y tono por empresa (v12):** las valoraciones 👍/👎, las lecciones y el perfil de tono se guardan con la empresa de la sesión y solo se leen, aplican o modifican dentro de ella; la empresa que envíe la app se ignora (`persistencia.Tabla`). Las listas de documentos en JSON (`"documentos": [...]`) también se revisan contra la empresa.

### 7.1 Protección de los documentos

| Tipo | Estado | Detalle |
|---|---|---|
| **Cifrado en tránsito** | Sí | La app habla con el backend por HTTPS (Render emite y renueva certificados TLS para `onrender.com` y dominios propios). El APK de producción no permite HTTP (`usesCleartextTraffic="false"`; solo en desarrollo se permite para el backend local). Backend → Supabase y backend → proveedores de IA también por HTTPS. |
| **Cifrado en reposo** | Según el proveedor | Supabase declara en su documentación de seguridad y en su DPA que la base de datos, los discos y los respaldos se cifran con AES-256 y que el tránsito usa TLS 1.2. No se puede verificar desde el código. |
| **Cifrado de extremo a extremo** | **No** | El backend y la IA necesitan leer el texto para analizarlo. Cifrarlo de extremo a extremo impediría el análisis, así que no se implementa. |

- **PDF originales:** en el bucket privado `documentos` de Supabase Storage (no hay enlaces públicos). Solo el backend los descarga, después de comprobar que el documento es de la empresa. No se borran: el visor de PDF los necesita.
- **Archivos temporales:** el backend guarda el archivo subido mientras lo procesa y lo borra al terminar, también si falla.
- **Proveedores de IA:** el texto de los fragmentos se envía a Gemini, Groq o NVIDIA para analizarlo. Aplican sus condiciones de uso.
- **Registros (logs):** no guardan tokens, contraseñas, preguntas ni contenido. Cada respuesta lleva `X-Request-ID` y los errores 5xx quedan en los logs de Render con ese id, la ruta (sin la consulta) y la duración (`registro.py`). No hay monitoreo externo (Sentry u otro).

## 8. IA y análisis

### 8.1 Proveedor
Los 14 agentes, el chat y el verificador pasan por `ia_config.py`. Gemini es el proveedor principal si existe
`GEMINI_API_KEY`; si no, se usa Groq. NVIDIA es obligatoria para los embeddings.

### 8.2 Análisis completo
- **Lectura del documento completo:**
  - PDF, con las tablas detectadas por `pdfplumber`.
  - Word (.docx), en orden y con sus tablas.
  - Excel, por hojas y con encabezados.
  - CSV.
  - Los formatos antiguos `.doc`/`.xls` no se aceptan; la app pide guardarlos como `.docx`/`.xlsx`.
- **Tablas:** cada tabla se guarda en Markdown con su título y nunca se mezcla con el texto.
  También se guarda completa (v10), así que el chat y el verificador la reciben entera aunque la búsqueda haya encontrado solo un trozo.
- **Búsqueda mixta (v10):** combina la búsqueda por significado con una por palabras exactas (cifras, años, siglas), sin importar tildes.
- **Documentos largos:** si lo relevante no cabe en un llamado, se analiza por partes con solape y después se combina.
- **Respuestas cortadas:** si una respuesta se corta por límite, el registro muestra `finish=length` o `MAX_TOKENS`.
- **Documentos antiguos:** los subidos antes de la extracción completa y de la v10 hay que volver a subirlos.

### 8.3 Verificación de respuestas
Cada respuesta del chat y cada señal alta o crítica pasa por tres capas:
1. **Código, sin IA:** busca cada cifra, página y cita en el documento.
2. **Otro modelo:** si Gemini redactó, revisa Groq; si Groq redactó, revisa NVIDIA.
3. **Corrección:** el texto se corrige una vez si algo no está respaldado, y se conserva el original.

El resultado es un sello: **Verificada**, **Con reservas** o **No verificable**.
Variables: `VERIFICAR_CHAT`, `VERIFICAR_ANALISIS`, `VERIFICADOR_PROVEEDOR` (`auto`) y `VERIFICADOR_SUBAGENTES` (`unificado` / `separado`).

### 8.4 Aprendizaje y tono
- **Lecciones:** con 3 o más 👎 de un agente se pueden generar lecciones. Cada lección queda pendiente hasta que se
  aprueba, se puede probar antes y se puede revertir. Hay un máximo de 5 activas por agente.
- **Perfil de tono:** el perfil de tono de la memoria se aprende de memorias anteriores y se aprueba antes de usarlo.
- **Si faltan las tablas:** si `valoraciones`, `lecciones` o `perfiles_tono` no existen, se guardan en
  `backend/datos_locales/`, que en Render se borra en cada despliegue.

## 9. Pruebas

Ninguna necesita llaves ni red: Supabase, la IA y el sistema operativo son simulados.

```bash
cd backend
python -m unittest test_seguridad test_ia_gemini test_analisis_documentos test_tablas_y_busqueda test_auditoria test_cors test_aislamiento test_preparar test_riesgos test_compromisos test_registro -v
cd ../app
flutter analyze
flutter test
```

| Archivo | Pruebas | Qué cubre |
|---|---|---|
| `backend/test_seguridad.py` | 21 | Sesión obligatoria, separación entre empresas, documentos con dueño |
| `backend/test_ia_gemini.py` | 10 | Proveedor Gemini, selector `AI_PROVIDER`, límites y respuestas cortadas |
| `backend/test_analisis_documentos.py` | 19 | Extracción de PDF, Word, Excel y CSV con tablas; análisis por partes |
| `backend/test_tablas_y_busqueda.py` | 12 | Tablas completas y búsqueda mixta (v10) |
| `backend/test_auditoria.py` | 14 | Acceso permitido, denegado, sin sesión, error, campos guardados y separación entre empresas en `/api/auditoria` |
| `backend/test_cors.py` | 7 | Origen permitido y no permitido, preflight con `Authorization`, configuración de producción |
| `backend/test_aislamiento.py` | 11 | Valoraciones, lecciones y perfil de tono por empresa; la empresa enviada por la app no sirve; listas JSON de documentos |
| `backend/test_preparar.py` | 8 | Respuestas sugeridas (claves cortas, reintento, varios lotes) y severidad de cada pregunta |
| `backend/test_riesgos.py` | 4 | Plazo solo con evidencia y urgencia por regla |
| `backend/test_compromisos.py` | 6 | Plan de acción por empresa, validaciones y funcionamiento sin la v12 |
| `backend/test_registro.py` | 5 | `X-Request-ID` y registro de errores sin datos sensibles |
| `app/test/app_test.dart` | 26 | Recorrido de todas las pantallas en celulares de 360 y 430 de ancho con letra al 130 %, login y registro con teclado, mensajes amigables, huella (activar, desactivar, reabrir, fallo, teléfono sin bloqueo, volver tras 5 minutos) |

Las migraciones v10 y v11 se probaron en un Postgres de Supabase local (`supabase/postgres` en Docker).
Esa prueba no reemplaza correrlas en el proyecto real.

## 10. Despliegue

1. **Backend en Render:** *New → Blueprint* con `render.yaml`. Completa las variables de 4.1 en *Environment*.
   - El plan gratuito se "duerme" tras 15 minutos sin uso y tarda cerca de un minuto en despertar.
2. **Base de datos:** corre las migraciones que falten, en el orden de 4.2.
3. **APK:**
   - **Local:** compila como en 4.5.
   - **Con Codemagic:** usa `codemagic.yaml`. Antes, en Codemagic → *Environment variables*, crea `SUPABASE_PUBLIC_URL` y
     `SUPABASE_PUBLIC_KEY`. Sin ellas, la app abre con el aviso "Falta configurar…".
4. **Entrega a testers:** Firebase App Distribution, o un enlace de descarga directa del APK.

## 11. Limitaciones y pendientes

Quedan fuera de la entrega del 2 de diciembre de 2026, a propósito:

- Cifrado de extremo a extremo de los documentos.
- Una base de datos independiente por cliente. Hoy hay una sola base, separada por empresa en el backend.
- Agente Competitivo con investigación de fuentes públicas. La pantalla "Comparar con competencia" está **oculta**
  porque su botón no tenía función. La comparación entre documentos cargados sigue en *Dashboard → Comparar*
  (modo "Competencia"), que aclara que no consulta fuentes externas.
- Preguntas durante y después de las sesiones del directorio, y seguimiento completo de compromisos.
- Monitoreo externo (Sentry u otro).
- Pruebas de punta a punta con Playwright.
- Rediseño de los 14 agentes y cambio de íconos (Material Icons → Lucide).

Otras limitaciones conocidas:

- **Huella y notificaciones:** se probaron con el sistema operativo simulado; falta probarlas en teléfonos reales.
- **Competencia:** para conectar la pantalla falta clasificar cada documento como interno o fuente pública, guardarlos en un espacio aparte y el agente competitivo que lea fuentes públicas.
- **Calidad por agente:** ver `docs/calidad_agentes.md`; no hay una evaluación individual con los modelos reales.
- **Sistema visual:** documentado en `docs/sistema_visual.md` (tokens y componentes reales); no hay un design system formal ni íconos Lucide.
- **Separación por empresa:** es lógica (una sola base, filtrada por el backend y cerrada con RLS), no una base por cliente.
- **Auditoría:** no tiene pantalla en la app (se consulta con `GET /api/auditoria` o en Supabase), y cualquier cuenta de la empresa
  puede leer el registro de su empresa porque aún no hay roles.
- **CORS:** si se publica la versión web en un dominio propio, hay que agregarlo en `CORS_ORIGINS`.
- **Gemini:** se probó con respuestas simuladas, falta una prueba con la llave real. El costo depende del tamaño del documento.
- **Páginas web del MVP:** `/dashboard.html`, `/memoria.html` e `/indicadores.html` no se incluyen en esta versión;
  esas rutas responden 404 porque falta la carpeta `backend/web/`. Se usa la app.
- **Evaluador del verificador:** `backend/pruebas/evaluar.py` no se incluye en esta versión.
- **Lo que se guarda en el teléfono** (chat, plan de acción, indicadores propios) no se sincroniza entre equipos.
- **La insignia "RUT válido"** solo comprueba el dígito verificador.
