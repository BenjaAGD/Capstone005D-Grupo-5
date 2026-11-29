import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:http/http.dart' as http;

import 'mensajes.dart';

/// Error legible para mostrar en pantalla.
class ApiError implements Exception {
  ApiError(this.message);
  final String message;
  @override
  String toString() => message;
}

/// Cliente HTTP del backend DIRECTA (main.py). Todas las rutas son las mismas que usa el index.html.
class Api {
  Api(this.baseUrl, {http.Client? client, this.token}) : _client = client ?? http.Client();

  String baseUrl;
  final http.Client _client;

  /// Entrega el token de la sesión (Supabase). Se envía en cada llamada como `Authorization: Bearer`.
  /// Si es null (pruebas), las llamadas salen sin token.
  final Future<String?> Function()? token;

  Future<Map<String, String>> _h([Map<String, String>? extra]) async {
    final t = token == null ? null : await token!();
    return {...?extra, if (t != null && t.isNotEmpty) 'Authorization': 'Bearer $t'};
  }

  /// Si el servidor devuelve `{"ok": false, "error": "texto técnico"}`, el texto se cambia por uno simple.
  static dynamic _limpiarError(dynamic j) {
    if (j is Map && j['error'] is String) j['error'] = mensajeAmigable(j['error']);
    return j;
  }

  static const _sesionVencida = 'Tu sesión venció o no es válida. Cierra sesión y vuelve a entrar.';

  static String _mensajeHttp(http.Response r) {
    if (r.statusCode == 401) return _sesionVencida;
    // El detalle técnico (código HTTP, excepción) queda en los registros del backend, no en pantalla.
    try {
      final j = jsonDecode(utf8.decode(r.bodyBytes));
      if (j is Map && j['error'] != null) return mensajeAmigable(j['error']);
    } catch (_) {}
    return r.statusCode == 404 ? 'No encontramos lo que buscabas.' : mensajeGenerico;
  }
  static const _timeout = Duration(seconds: 8);

  Uri _u(String path, [Map<String, String>? q]) {
    final base = baseUrl.endsWith('/') ? baseUrl.substring(0, baseUrl.length - 1) : baseUrl;
    return Uri.parse('$base$path').replace(queryParameters: q);
  }

  dynamic _decode(http.Response r) {
    if (r.statusCode < 200 || r.statusCode >= 300) throw ApiError(_mensajeHttp(r));
    return _limpiarError(jsonDecode(utf8.decode(r.bodyBytes)));
  }

  Future<dynamic> getJson(String path, {Map<String, String>? query, Duration? timeout}) async {
    try {
      final r = await _client.get(_u(path, query), headers: await _h()).timeout(timeout ?? _timeout);
      return _decode(r);
    } on ApiError {
      rethrow;
    } on TimeoutException {
      throw ApiError('La respuesta está tardando más de lo normal. Intenta nuevamente en unos segundos.');
    } catch (e) {
      throw ApiError(mensajeSinConexion);
    }
  }

  Future<dynamic> postForm(String path, Map<String, String> fields) async {
    try {
      final req = http.MultipartRequest('POST', _u(path))
        ..fields.addAll(fields)
        ..headers.addAll(await _h());
      final r = await http.Response.fromStream(await _client.send(req).timeout(const Duration(minutes: 3)));
      return _decode(r);
    } on ApiError {
      rethrow;
    } catch (e) {
      throw ApiError(mensajeSinConexion);
    }
  }

  Future<dynamic> postJson(String path, Object body) async {
    try {
      final r = await _client
          .post(_u(path), headers: await _h({'Content-Type': 'application/json'}), body: jsonEncode(body))
          .timeout(const Duration(minutes: 3));
      return _decode(r);
    } on ApiError {
      rethrow;
    } catch (e) {
      throw ApiError(mensajeSinConexion);
    }
  }

  Future<dynamic> delete(String path) async {
    try {
      return _decode(await _client.delete(_u(path), headers: await _h()).timeout(_timeout));
    } on ApiError {
      rethrow;
    } catch (e) {
      throw ApiError(mensajeSinConexion);
    }
  }

  /// Sube un archivo (multipart) — POST /api/subir-informe/.
  Future<dynamic> upload(String path, Map<String, String> fields, String fileField, String fileName, Uint8List bytes) async {
    try {
      final req = http.MultipartRequest('POST', _u(path))
        ..fields.addAll(fields)
        ..headers.addAll(await _h())
        ..files.add(http.MultipartFile.fromBytes(fileField, bytes, filename: fileName));
      final r = await http.Response.fromStream(await _client.send(req).timeout(const Duration(minutes: 5)));
      return _decode(r);
    } on ApiError {
      rethrow;
    } catch (e) {
      throw ApiError('No pudimos subir el archivo. Intenta nuevamente en unos segundos.');
    }
  }

  /// Descarga binaria (PDF / Excel). [form] = multipart; [json] = cuerpo JSON.
  Future<Uint8List> download(String path, {Map<String, String>? form, Object? json}) async {
    http.Response r;
    try {
      if (form != null) {
        final req = http.MultipartRequest('POST', _u(path))
          ..fields.addAll(form)
          ..headers.addAll(await _h());
        r = await http.Response.fromStream(await _client.send(req).timeout(const Duration(minutes: 3)));
      } else {
        r = await _client
            .post(_u(path), headers: await _h({'Content-Type': 'application/json'}), body: jsonEncode(json ?? {}))
            .timeout(const Duration(minutes: 3));
      }
    } catch (e) {
      throw ApiError(mensajeSinConexion);
    }
    if (r.statusCode != 200) throw ApiError(_mensajeHttp(r));
    return r.bodyBytes;
  }

  /// Descarga binaria con GET (por ejemplo, el PDF de un borrador ya generado).
  Future<Uint8List> getBytes(String path) async {
    http.Response r;
    try {
      r = await _client.get(_u(path), headers: await _h()).timeout(const Duration(minutes: 3));
    } catch (e) {
      throw ApiError(mensajeSinConexion);
    }
    if (r.statusCode != 200) throw ApiError(_mensajeHttp(r));
    return r.bodyBytes;
  }

  Future<dynamic> putJson(String path, Object body) async {
    try {
      final r = await _client
          .put(_u(path), headers: await _h({'Content-Type': 'application/json'}), body: jsonEncode(body))
          .timeout(const Duration(minutes: 2));
      return _decode(r);
    } on ApiError {
      rethrow;
    } catch (e) {
      throw ApiError(mensajeSinConexion);
    }
  }

  /// Respuesta del chat por Server-Sent Events (POST /api/consultar-stream/).
  /// Emite mapas con "chunk", "fuentes", "agente" o "error".
  Stream<Map<String, dynamic>> sse(String path, Map<String, String> fields) async* {
    final req = http.MultipartRequest('POST', _u(path))
      ..fields.addAll(fields)
      ..headers.addAll(await _h());
    final resp = await _client.send(req).timeout(const Duration(minutes: 4));
    if (resp.statusCode == 401) throw ApiError(_sesionVencida);
    if (resp.statusCode != 200) throw ApiError(mensajeGenerico);
    var buffer = '';
    await for (final parte in resp.stream.transform(utf8.decoder)) {
      buffer += parte;
      final lineas = buffer.split('\n');
      buffer = lineas.removeLast();
      for (final l in lineas) {
        final m = _linea(l);
        if (m != null) yield m;
      }
    }
    final m = _linea(buffer);
    if (m != null) yield m;
  }

  Map<String, dynamic>? _linea(String l) {
    final t = l.trim();
    if (!t.startsWith('data:')) return null;
    final p = t.substring(5).trim();
    if (p.isEmpty || p == '[DONE]') return null;
    try {
      final j = _limpiarError(jsonDecode(p));
      return j is Map<String, dynamic> ? j : null;
    } catch (_) {
      return null;
    }
  }
}
