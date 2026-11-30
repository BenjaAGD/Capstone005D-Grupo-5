# Sistema visual de DIRECTA GG (lo que la app usa hoy)

Documentado desde el código: `app/lib/core/theme.dart` (colores y tipografía) y
`app/lib/widgets/common.dart` (componentes). No es un rediseño: describe lo existente para usarlo de
forma consistente.

## 1. Principios

- **Solo celular:** pantallas pensadas para 360–430 dp de ancho. Las pruebas recorren todas las
  pantallas en 360×640 y 430×932 con el texto del sistema al 130 % y fallan si algo se desborda.
- **Zonas táctiles de 48 dp** como mínimo en botones y filas tocables.
- **Tema claro ("Hielo") y oscuro**, con los mismos nombres de color. El tamaño de letra se ajusta en
  Ajustes (80 %–140 %) sobre el del sistema.
- **Sin datos técnicos en pantalla:** los errores pasan por `mensajeAmigable` (`core/mensajes.dart`).

## 2. Color

**Marca (`Brand`):**

| Token | Valor | Uso |
|---|---|---|
| `accent` | `#06B6D4` | Botón principal, barras, acentos |
| `accent2` | `#22D3EE` | Texto de acento en tema oscuro |
| `accentInk` | `#0E7490` | Texto de acento en tema claro |
| `onAccent` | `#062B31` | Texto sobre el botón principal |
| `gold` / `purple` | `#C9A84C` / `#C77DFF` | Detalles de gráficos |

**Semánticos (`GgColors`, se leen con `context.c`):**

| Token | Claro | Oscuro | Uso |
|---|---|---|---|
| `bg` / `surface` | `#EAF2F8` / `#F8FBFE` | `#070710` / `#14141F` | Fondo y tarjetas |
| `text` / `text2` / `text3` | `#0B1220` / `#566072` / `#667085` | `#F0EEF8` / `#A6A6BE` / `#8A8AA6` | Texto principal, secundario y de apoyo |
| `border` | `#CFE0EC` | `#26263A` | Bordes de tarjetas y campos |
| `crit` | `#D61F45` | `#FF2D55` | Severidad crítica, errores |
| `high` | `#C94444` | `#E05A5A` | Severidad alta |
| `med` | `#C77422` | `#F4A261` | Severidad media, avisos |
| `low` | `#2E9E5B` | `#50C878` | Severidad baja, verificado, completado |
| `info` | `#3B82C4` | `#4A9FD4` | Información |

La severidad siempre se muestra con `SevPill` y `normSev()` (`core/sev.dart`), con la misma regla que el backend.

## 3. Tipografía

- **Inter** para todo el texto y **JetBrains Mono** para cifras destacadas (Google Fonts).
- Escala única `Fs` (las pantallas no usan tamaños sueltos):

| Token | dp | Uso |
|---|---|---|
| `xxs` / `xs` | 10 / 11 | Etiquetas de gráficos, menú inferior |
| `sm` / `md` | 12 / 13 | Texto secundario y de apoyo |
| `body` | 14 | Cuerpo |
| `lg` / `reading` | 15 / 16 | Títulos de tarjeta, lectura de documentos |
| `xl` / `xxl` | 18 / 21 | Títulos de sección y de página |
| `display` / `hero` / `giant` | 24 / 28 / 44 | Cifras destacadas y puntaje principal |

## 4. Componentes reutilizables (`widgets/common.dart`)

| Componente | Para qué |
|---|---|
| `GgCard` | Tarjeta base (fondo `surface`, borde y radio comunes) |
| `PageHead`, `SecTitle` | Título y subtítulo de pantalla; título de sección |
| `GgButton` | Botón principal, `ghost` (secundario), `small`, `danger`, con estado `loading` |
| `ChipBtn` | Filtros seleccionables |
| `Pill`, `SevPill`, `AgentBadge` | Etiquetas; severidad; insignia de agente |
| `KpiTile`, `KpiStrip`, `GridCols`, `ScoreRing`, `GgBar` | Cifras, rejillas, anillo de puntaje y barras |
| `KvRow`, `SigRow` | Filas clave-valor y filas de señal |
| `EmptyState` | Estado vacío o de carga con acción |
| `BackendAviso` | Aviso de conexión sin datos técnicos |
| `MarkdownLite` | Respuestas de la IA con títulos, listas y tablas legibles en celular |
| `GgSelect` | Selector con etiqueta |

## 5. Íconos

Se mantienen **Material Icons** (incluidos en Flutter; más de 300 usos en la app). Cambiar a Lucide
implicaría una dependencia nueva y revisar cada pantalla sin mejorar una función, así que no se hizo
para esta entrega. Si se adopta más adelante, conviene hacerlo con un solo archivo que traduzca los
íconos usados, no pantalla por pantalla.

## 6. Inconsistencias conocidas

- Algunas pantallas todavía arman tarjetas con `Container` y `BoxDecoration` en vez de `GgCard`
  (por ejemplo, las tareas del plan de acción).
- Hay estilos de texto escritos en cada pantalla con `TextStyle(fontSize: Fs.…)`; no existe una
  lista cerrada de estilos de texto con nombre.
