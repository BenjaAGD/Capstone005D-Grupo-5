import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import 'models.dart' show listaDe;
import 'sev.dart' show normSev;

/// Notificaciones del sistema (Android) con barra de progreso para trabajos largos:
/// indexación y análisis de documentos, y generación de la memoria.
/// En web u otras plataformas no hace nada; nunca lanza errores hacia la app.
class Notificaciones {
  Notificaciones._();
  static const _canal = MethodChannel('directa/notif');

  static const idDocumento = 4101;
  static const idMemoria = 4102;

  static bool get _android => !kIsWeb && defaultTargetPlatform == TargetPlatform.android;
  static bool _permisoPedido = false;

  /// Pide el permiso de notificaciones (Android 13+) una sola vez por sesión.
  static Future<void> pedirPermiso() async {
    if (!_android || _permisoPedido) return;
    _permisoPedido = true;
    try {
      await _canal.invokeMethod<void>('permiso');
    } catch (_) {}
  }

  /// Permiso para ver archivos guardados antes de reinstalar la app (solo Android 10–12).
  static Future<void> pedirPermisoArchivos() async {
    if (!_android) return;
    try {
      await _canal.invokeMethod<void>('permisoArchivos');
    } catch (_) {}
  }

  /// [valor] de 0 a 100; usa -1 para una barra sin porcentaje.
  static Future<void> progreso(int id, String titulo, String texto, {int valor = -1}) async {
    if (!_android) return;
    try {
      await _canal.invokeMethod<void>('progreso', {'id': id, 'titulo': titulo, 'texto': texto, 'valor': valor});
    } catch (_) {}
  }

  static Future<void> listo(int id, String titulo, String texto) async {
    if (!_android) return;
    try {
      await _canal.invokeMethod<void>('listo', {'id': id, 'titulo': titulo, 'texto': texto});
    } catch (_) {}
  }

  static Future<void> cerrar(int id) async {
    if (!_android) return;
    try {
      await _canal.invokeMethod<void>('cerrar', {'id': id});
    } catch (_) {}
  }

  // ---------------------------------------------------------------- alertas de riesgo
  static const idRiesgo = 4103;

  /// Qué hacer cuando se toca una notificación con destino (por ejemplo, abrir la pestaña Análisis).
  static void Function(String destino)? alAbrir;

  /// Alerta (canal "Alertas de riesgo") que al tocarla abre [destino] en la app.
  static Future<void> riesgo(String titulo, String texto, {String destino = 'analisis'}) async {
    if (!_android) return;
    try {
      await _canal.invokeMethod<void>('riesgo', {'id': idRiesgo, 'titulo': titulo, 'texto': texto, 'destino': destino});
    } catch (_) {}
  }

  /// Escucha los toques en notificaciones mientras la app está abierta.
  static void escuchar() {
    if (!_android) return;
    _canal.setMethodCallHandler((call) async {
      if (call.method == 'abrir' && call.arguments != null) alAbrir?.call('${call.arguments}');
    });
  }

  /// Si la app se abrió tocando una notificación, a qué pestaña ir (una sola vez).
  static Future<String?> destinoInicial() async {
    if (!_android) return null;
    try {
      return await _canal.invokeMethod<String>('destinoInicial');
    } catch (_) {
      return null;
    }
  }
}

/// Título y texto de la alerta al terminar un análisis, o null si no hay señales críticas ni altas
/// (las contradichas por el verificador ya vienen bajadas a severidad baja).
({String titulo, String texto})? mensajeRiesgos(String nombreDocumento, Map<String, Map<String, dynamic>>? analisis) {
  var criticas = 0, altas = 0;
  for (final r in (analisis ?? const <String, Map<String, dynamic>>{}).values) {
    for (final s in listaDe(r, 'senales')) {
      final sev = normSev(s['severidad']);
      if (sev == 'crítica') criticas++;
      if (sev == 'alta') altas++;
    }
  }
  if (criticas + altas == 0) return null;
  String cuenta(int n, String uno, String varios) => '$n ${n == 1 ? uno : varios}';
  final partes = [
    if (criticas > 0) cuenta(criticas, 'señal crítica', 'señales críticas'),
    if (altas > 0) cuenta(altas, criticas > 0 ? 'alta' : 'señal alta', criticas > 0 ? 'altas' : 'señales altas'),
  ];
  final verbo = criticas + altas == 1 ? 'Se detectó' : 'Se detectaron';
  final requiere = criticas + altas == 1 ? 'requiere' : 'requieren';
  return (
    titulo: 'Análisis completado: $nombreDocumento',
    texto: '$verbo ${partes.join(' y ')} que $requiere revisión. Toca para ver el detalle.',
  );
}
