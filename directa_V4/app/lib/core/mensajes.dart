/// Mensajes para el gerente: nunca muestran detalles técnicos (excepciones, URLs, códigos HTTP,
/// nombres de modelos o del servidor). El detalle técnico queda en los registros del backend.
library;

/// Cuando no hay conexión con el servidor.
const mensajeSinConexion = 'No pudimos conectar. Intenta nuevamente en unos segundos.';

/// Cuando algo falló y el detalle no sirve al usuario.
const mensajeGenerico = 'Algo no salió bien. Intenta nuevamente en unos segundos.';

// Señales de que un texto es técnico (viene de una excepción o del servidor).
final _tecnico = RegExp(
  r'Traceback|Exception|Error\b|errno|Errno|HTTP ?\d{3}|status(?: code)? ?\d{3}|respondió \d{3}|https?://|'
  r'localhost|\d+\.\d+\.\d+\.\d+|[{}\[\]<>]|\b[a-z]+_[a-z_]+\b|::|\.py\b|\bline \d+|Timeout|timed out|'
  r'\bJSON\b|\bjson\b|[Ss]upabase|[Pp]ostgres|PGRST|NoneType|object has no|attribute|KeyError|TypeError|'
  r'ValueError|SocketException|Failed host lookup|[Gg]roq|NVIDIA|[Nn]vidia|[Gg]emini|api[ _-]?key|stack|'
  r'Bad state|Null check|FormatException|ClientException|\bLLM\b|proveedores? (?:de )?IA|modelo de IA',
);

const _prefijos = ['Exception: ', 'ApiError: ', 'Bad state: ', 'DIRECTA: '];

/// true si el texto tiene pinta de mensaje técnico.
bool pareceTecnico(String texto) => texto.length > 300 || _tecnico.hasMatch(texto);

String _sinPrefijos(String t) {
  var x = t.trim();
  var cambio = true;
  while (cambio) {
    cambio = false;
    for (final p in _prefijos) {
      if (x.startsWith(p)) {
        x = x.substring(p.length).trim();
        cambio = true;
      }
    }
  }
  return x;
}

/// Convierte un error (o un texto del servidor) en un mensaje simple para mostrar en pantalla.
/// Si el texto es técnico, devuelve [siTecnico] o el mensaje genérico. Si empieza con una frase
/// propia (`No se pudo generar el PDF: detalle técnico`), conserva esa frase y quita el detalle.
String mensajeAmigable(Object? error, {String? siTecnico}) {
  final t = _sinPrefijos('${error ?? ''}');
  if (t.isEmpty) return siTecnico ?? mensajeGenerico;
  if (!pareceTecnico(t)) return t;
  final i = t.indexOf(': ');
  if (i > 0) {
    final frase = t.substring(0, i).trim();
    if (frase.length >= 8 && !pareceTecnico(frase)) {
      return '$frase. Intenta nuevamente en unos segundos.';
    }
  }
  return siTecnico ?? mensajeGenerico;
}
