import 'dart:convert';

import 'package:shared_preferences/shared_preferences.dart';

/// Guardado local en el teléfono (equivale al localStorage del index.html).
/// Mismas claves que el MVP para que se reconozca qué se guarda.
class Store {
  Store._(this._p, [this._prefix = '']);
  final String _prefix;
  String _key(String k) => '$_prefix$k';
  Store forUser(String id) => Store._(_p, 'directa.user.$id.');
  final SharedPreferences _p;

  static Future<Store> open() async => Store._(await SharedPreferences.getInstance());

  static const kApi = 'directa_api';
  static const kTheme = 'directa_theme';
  static const kFont = 'directa_font_scale';
  static const kDoc = 'directa_doc_activo';
  static const kInforme = 'directa_informe_v2';
  static const kChats = 'directa_chats_v2';
  static const kAcciones = 'directa_dashboard_acciones_v1';
  static const kMemoria = 'directa_memoria_v1';
  static const kIndPropios = 'directa_indicadores_propios_v1';
  static const kIndAjustes = 'directa_indicadores_ajustes_v1';
  static const kAgente = 'directa_agente_actual';
  static const kRuta = 'directa_ruta_preguntas_v1';
  static const kPrep = 'directa_preparar_reunion_v1';
  static const kValoraciones = 'directa_valoraciones_v1';
  static const kAsistentePos = 'directa_asistente_pos_v1';
  static const kAsistenteAyuda = 'directa_asistente_ayuda_v1';
  /// Documentos cuyo aviso de riesgos ya se mostró (para no repetirlo).
  static const kRiesgosAvisados = 'directa_riesgos_avisados_v1';

  String? getString(String k) => _p.getString(_key(k));
  Future<void> setString(String k, String? v) async {
    if (v == null) {
      await _p.remove(_key(k));
    } else {
      await _p.setString(_key(k), v);
    }
  }

  double? getDouble(String k) => _p.getDouble(_key(k));
  Future<void> setDouble(String k, double v) => _p.setDouble(_key(k), v);

  T getJson<T>(String k, T def) {
    final s = _p.getString(_key(k));
    if (s == null) return def;
    try {
      final v = jsonDecode(s);
      return v is T ? v : def;
    } catch (_) {
      return def;
    }
  }

  Future<void> setJson(String k, Object? v) => _p.setString(_key(k), jsonEncode(v));
}
