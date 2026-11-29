# -*- coding: utf-8 -*-
"""Extracción de texto y TABLAS de los documentos para los agentes (PDF, Word, Excel y CSV).

Por qué existe: antes las tablas llegaban a la IA desordenadas (celdas sueltas en el texto, sin
encabezados) y los fragmentos se cortaban cada 1000 caracteres partiendo las tablas por la mitad.
Aquí cada tabla se convierte a Markdown, con su título o contexto, y nunca se mezcla con el texto
que la rodea. Los fragmentos respetan las tablas: si una es muy larga se parte por filas y cada
parte repite el título y el encabezado.

Todas las funciones devuelven una lista de (texto, número_de_página o de sección).
"""
import csv
import io
import re
from datetime import date, datetime

TAM_FRAGMENTO = 1500          # caracteres de texto corrido por fragmento
SOLAPE_FRAGMENTO = 200        # solapamiento entre fragmentos de texto
MAX_TABLA_FRAGMENTO = 3000    # una tabla más larga se parte por filas, repitiendo el encabezado
FILAS_POR_BLOQUE_HOJA = 80    # filas de Excel/CSV por "página"
CHARS_POR_SECCION = 4000      # Word no tiene páginas: se agrupa en secciones de este tamaño


class FormatoNoSoportado(Exception):
    """Mensaje pensado para el usuario (se muestra tal cual en la app)."""


# --------------------------------------------------------------------------- tablas

def _celda(valor):
    if valor is None:
        return ""
    if isinstance(valor, datetime):
        return valor.strftime("%Y-%m-%d %H:%M") if (valor.hour or valor.minute) else valor.strftime("%Y-%m-%d")
    if isinstance(valor, date):
        return valor.strftime("%Y-%m-%d")
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    texto = re.sub(r"\s+", " ", str(valor)).strip()
    return texto.replace("|", "/")


def tabla_markdown(filas, titulo=None):
    """Filas (listas de celdas) → tabla Markdown con encabezado. Quita filas y columnas vacías.
    Devuelve '' si no queda una tabla de al menos 2 filas y 2 columnas."""
    filas = [[_celda(c) for c in (f or [])] for f in (filas or [])]
    filas = [f for f in filas if any(f)]
    if not filas:
        return ""
    ancho = max(len(f) for f in filas)
    filas = [f + [""] * (ancho - len(f)) for f in filas]
    columnas = [j for j in range(ancho) if any(f[j] for f in filas)]
    filas = [[f[j] for j in columnas] for f in filas]
    if len(filas) < 2 or len(columnas) < 2:
        return ""
    encabezado = [c or f"Columna {i + 1}" for i, c in enumerate(filas[0])]
    lineas = ["| " + " | ".join(encabezado) + " |", "| " + " | ".join("---" for _ in encabezado) + " |"]
    lineas += ["| " + " | ".join(f) + " |" for f in filas[1:]]
    cabeza = f"Tabla: {titulo.strip()}\n" if titulo and titulo.strip() else ""
    return cabeza + "\n".join(lineas)


def _es_linea_tabla(linea):
    return linea.lstrip().startswith("|")


# --------------------------------------------------------------------------- fragmentos

def _bloques(texto):
    """Separa el texto en bloques ('texto', contenido) y ('tabla', titulo, encabezado, filas)."""
    lineas = (texto or "").splitlines()
    bloques, buffer, i = [], [], 0
    while i < len(lineas):
        if _es_linea_tabla(lineas[i]):
            tabla = []
            while i < len(lineas) and _es_linea_tabla(lineas[i]):
                tabla.append(lineas[i].strip())
                i += 1
            titulo = ""
            # El título es la línea "Tabla: ..." o la última línea corta justo encima.
            while buffer and not buffer[-1].strip():
                buffer.pop()
            if buffer and (buffer[-1].startswith("Tabla:") or len(buffer[-1].strip()) <= 120):
                titulo = buffer.pop().strip()
            if any(x.strip() for x in buffer):
                bloques.append(("texto", "\n".join(buffer)))
            buffer = []
            sep = 2 if len(tabla) >= 2 and re.match(r"^\|[\s:\-|]+\|?$", tabla[1]) else 1
            bloques.append(("tabla", titulo, tabla[:sep], tabla[sep:]))
        else:
            buffer.append(lineas[i])
            i += 1
    if any(x.strip() for x in buffer):
        bloques.append(("texto", "\n".join(buffer)))
    return bloques


def _partir_texto(texto, tam, solape):
    try:
        from langchain_text_splitters import RecursiveCharacterTextSplitter
        return RecursiveCharacterTextSplitter(chunk_size=tam, chunk_overlap=solape).split_text(texto)
    except ImportError:  # respaldo simple si la librería no está
        pasos = max(1, tam - solape)
        return [texto[i:i + tam] for i in range(0, len(texto), pasos)]


def _partir_tabla(titulo, encabezado, filas, maximo):
    cabeza = (titulo + "\n" if titulo else "") + "\n".join(encabezado)
    completo = cabeza + ("\n" + "\n".join(filas) if filas else "")
    if len(completo) <= maximo or not filas:
        return [completo]
    partes, actual, largo = [], [], len(cabeza)
    for fila in filas:
        if actual and largo + len(fila) + 1 > maximo:
            partes.append(actual)
            actual, largo = [], len(cabeza)
        actual.append(fila)
        largo += len(fila) + 1
    if actual:
        partes.append(actual)
    salida = []
    for n, grupo in enumerate(partes):
        t = titulo if n == 0 else f"{titulo or 'Tabla'} (continuación {n + 1}/{len(partes)})"
        salida.append((t + "\n" if t else "") + "\n".join(encabezado) + "\n" + "\n".join(grupo))
    return salida


def dividir_en_fragmentos(texto, tam=TAM_FRAGMENTO, solape=SOLAPE_FRAGMENTO, max_tabla=MAX_TABLA_FRAGMENTO):
    """Fragmentos para buscar y analizar: el texto se parte con solapamiento; las tablas van
    enteras (con su título) o, si son largas, por filas repitiendo título y encabezado."""
    salida = []
    for b in _bloques(texto):
        if b[0] == "texto":
            salida += [s.strip() for s in _partir_texto(b[1].strip(), tam, solape) if s.strip()]
        else:
            salida += [s.strip() for s in _partir_tabla(b[1], b[2], b[3], max_tabla) if s.strip()]
    return salida


# --------------------------------------------------------------------------- tablas completas

def _celdas_fila(linea):
    l = (linea or "").strip()
    if l.startswith("|"):
        l = l[1:]
    if l.endswith("|"):
        l = l[:-1]
    return [c.strip() for c in l.split("|")]


def _es_separador(linea):
    return bool(re.match(r"^\|?[\s:\-|]+\|?$", (linea or "").strip())) and "-" in linea


def tablas_de_texto(texto):
    """Cada tabla del texto, completa: [{'titulo', 'encabezado', 'filas', 'markdown'}].
    El markdown es el mismo que tendría el fragmento si la tabla no se partiera."""
    salida = []
    for b in _bloques(texto):
        if b[0] != "tabla" or not b[3]:
            continue
        titulo, encabezado, filas = b[1], b[2], b[3]
        nombre = titulo[len("Tabla:"):].strip() if titulo.startswith("Tabla:") else titulo.strip()
        salida.append({
            "titulo": nombre,
            "encabezado": _celdas_fila(encabezado[0]),
            "filas": [_celdas_fila(f) for f in filas if not _es_separador(f)],
            "markdown": ((titulo + "\n") if titulo else "") + "\n".join(encabezado) + "\n" + "\n".join(filas),
        })
    return salida


def es_fragmento_de_tabla(contenido):
    return any(_es_linea_tabla(l) for l in (contenido or "").splitlines())


def tabla_de_fragmento(contenido, tablas):
    """De `tablas` (dicts con 'markdown'), la tabla a la que pertenece este fragmento: la que
    contiene su primera fila de datos (o su encabezado, si el fragmento no trae filas)."""
    filas = [l.strip() for l in (contenido or "").splitlines() if _es_linea_tabla(l) and not _es_separador(l)]
    if not filas:
        return None
    clave = filas[1] if len(filas) > 1 else filas[0]
    for t in tablas or []:
        lineas = {l.strip() for l in (t.get("markdown") or "").splitlines()}
        if clave in lineas and filas[0] in lineas:
            return t
    return None


# --------------------------------------------------------------------------- PDF

def _tabla_valida(filas):
    filas = [f for f in (filas or []) if any((c or "").strip() for c in f)]
    if len(filas) < 2:
        return False
    llenas = max(sum(1 for c in f if (c or "").strip()) for f in filas)
    return llenas >= 2


def _ultima_linea(texto):
    for linea in reversed((texto or "").splitlines()):
        if linea.strip():
            return linea.strip()[:120]
    return ""


def _pagina_pdf_con_tablas(pagina, numero):
    """Texto de la página en orden, con cada tabla en Markdown en su lugar. None si no hay tablas."""
    tablas = []
    for t in pagina.find_tables():
        filas = t.extract()
        if _tabla_valida(filas):
            tablas.append((t.bbox, filas))
    if not tablas:
        return None
    cajas = [bbox for bbox, _ in tablas]

    def fuera_de_tablas(obj):
        if obj.get("object_type") != "char":
            return True
        cx = (obj["x0"] + obj["x1"]) / 2
        cy = (obj["top"] + obj["bottom"]) / 2
        return not any(x0 - 1 <= cx <= x1 + 1 and top - 1 <= cy <= bottom + 1 for x0, top, x1, bottom in cajas)

    sin_tablas = pagina.filter(fuera_de_tablas)

    def franja(y0, y1):
        if y1 - y0 < 2:
            return ""
        try:
            recorte = sin_tablas.crop((0, max(0, y0), pagina.width, min(pagina.height, y1)), strict=False)
            return recorte.extract_text(use_text_flow=True) or ""
        except Exception:
            return ""

    partes, y = [], 0.0
    for (x0, top, x1, bottom), filas in sorted(tablas, key=lambda t: t[0][1]):
        arriba = franja(y, top)
        if arriba.strip():
            partes.append(arriba.strip())
        titulo = _ultima_linea(arriba) or f"página {numero}"
        partes.append(tabla_markdown(filas, titulo))
        y = max(y, bottom)
    resto = franja(y, pagina.height)
    if resto.strip():
        partes.append(resto.strip())
    return "\n\n".join(p for p in partes if p)


def mejorar_tablas_pdf(ruta, paginas_base):
    """Reemplaza las páginas que tienen tablas con líneas por una versión con las tablas en
    Markdown (pdfplumber). Las demás páginas quedan como estaban. Si pdfplumber no está o falla,
    devuelve las páginas base sin cambios."""
    try:
        import pdfplumber
    except ImportError:
        print("[PDF] pdfplumber no está instalado; tablas con el método anterior", flush=True)
        return paginas_base
    por_numero = {n: t for t, n in paginas_base}
    try:
        with pdfplumber.open(ruta) as pdf:
            for numero, pagina in enumerate(pdf.pages, start=1):
                try:
                    texto = _pagina_pdf_con_tablas(pagina, numero)
                except Exception as e:  # noqa: BLE001 - una página rara no debe botar el documento
                    print(f"[PDF] Página {numero}: no se pudieron leer sus tablas ({e})", flush=True)
                    texto = None
                if texto and texto.strip():
                    por_numero[numero] = texto
    except Exception as e:  # noqa: BLE001
        print(f"[PDF] pdfplumber falló ({e}); tablas con el método anterior", flush=True)
        return paginas_base
    return [(por_numero[n], n) for n in sorted(por_numero)]


def filas_heuristicas_a_markdown(filas_texto, titulo):
    """Las filas 'Etiqueta | 1,2 | 3,4' del método anterior (tablas sin líneas) → Markdown."""
    filas = [[c.strip() for c in linea.split("|")] for linea in (filas_texto or "").splitlines() if linea.strip()]
    return tabla_markdown(filas, titulo)


# --------------------------------------------------------------------------- Word

def _filas_tabla_word(tabla):
    filas = []
    for fila in tabla.rows:
        celdas, vistas = [], set()
        for celda in fila.cells:
            # Las celdas combinadas aparecen repetidas: se toman una sola vez.
            if id(celda._tc) in vistas:
                continue
            vistas.add(id(celda._tc))
            celdas.append(celda.text)
        filas.append(celdas)
    return filas


def extraer_docx(ruta):
    """Párrafos y tablas en el orden del documento (antes las tablas iban al final)."""
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    documento = docx.Document(ruta)
    partes, previo = [], ""
    for elemento in documento.element.body.iterchildren():
        etiqueta = elemento.tag.rsplit("}", 1)[-1]
        if etiqueta == "p":
            p = Paragraph(elemento, documento)
            texto = p.text.strip()
            if not texto:
                continue
            estilo = (p.style.name if p.style is not None else "") or ""
            if estilo.lower().startswith(("heading", "título", "titulo")):
                texto = "## " + texto
            partes.append(texto)
            previo = texto.lstrip("# ")
        elif etiqueta == "tbl":
            md = tabla_markdown(_filas_tabla_word(Table(elemento, documento)), previo[:120] or None)
            if md:
                partes.append(md)
    return _agrupar_en_secciones(partes)


def _agrupar_en_secciones(partes):
    secciones, actual, largo = [], [], 0
    for parte in partes:
        if actual and largo + len(parte) > CHARS_POR_SECCION:
            secciones.append("\n\n".join(actual))
            actual, largo = [], 0
        actual.append(parte)
        largo += len(parte) + 2
    if actual:
        secciones.append("\n\n".join(actual))
    return [(s, i + 1) for i, s in enumerate(secciones)]


# --------------------------------------------------------------------------- Excel y CSV

def _hoja_a_bloques(nombre, filas):
    filas = [list(f) for f in filas if any(_celda(c) for c in f)]
    if not filas:
        return []
    encabezado, datos = filas[0], filas[1:]
    if not datos:
        return [f"[Hoja: {nombre}]\n" + " | ".join(_celda(c) for c in encabezado)]
    bloques = []
    for i in range(0, len(datos), FILAS_POR_BLOQUE_HOJA):
        tramo = datos[i:i + FILAS_POR_BLOQUE_HOJA]
        rango = f"filas {i + 2} a {i + 1 + len(tramo)}"
        md = tabla_markdown([encabezado] + tramo, f"Hoja {nombre} ({rango})")
        if md:
            bloques.append(f"[Hoja: {nombre}]\n{md}")
    return bloques


def extraer_xlsx(ruta):
    import openpyxl

    libro = openpyxl.load_workbook(ruta, data_only=True, read_only=True)
    paginas = []
    try:
        for hoja in libro.worksheets:
            for bloque in _hoja_a_bloques(hoja.title, hoja.iter_rows(values_only=True)):
                paginas.append((bloque, len(paginas) + 1))
    finally:
        libro.close()
    return paginas


def extraer_csv(ruta):
    with open(ruta, "rb") as f:
        crudo = f.read()
    texto = None
    for codificacion in ("utf-8-sig", "latin-1"):
        try:
            texto = crudo.decode(codificacion)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialecto = csv.Sniffer().sniff(texto[:5000], delimiters=",;\t|")
    except csv.Error:
        dialecto = csv.excel
    filas = list(csv.reader(io.StringIO(texto), dialecto))
    return [(b, i + 1) for i, b in enumerate(_hoja_a_bloques("CSV", filas))]


def mensaje_formato_antiguo(ext):
    nuevo = {"doc": "Word (.docx) o PDF", "xls": "Excel (.xlsx) o CSV"}.get(ext, "PDF")
    return (f"El formato .{ext} es antiguo y no se puede leer. Guárdalo como {nuevo} "
            "y vuelve a subirlo.")
