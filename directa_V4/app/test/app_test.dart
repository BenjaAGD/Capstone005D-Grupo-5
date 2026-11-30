import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:provider/provider.dart';
import 'package:shared_preferences/shared_preferences.dart';

import 'package:directa_gg_app/core/api.dart';
import 'package:directa_gg_app/core/desbloqueo.dart';
import 'package:directa_gg_app/core/mensajes.dart';
import 'package:directa_gg_app/core/notificaciones.dart';
import 'package:directa_gg_app/core/sev.dart';
import 'package:directa_gg_app/core/store.dart';
import 'package:directa_gg_app/core/theme.dart';
import 'package:directa_gg_app/main.dart';
import 'package:directa_gg_app/screens/ajustes_screen.dart';
import 'package:directa_gg_app/screens/dashboard_screen.dart' show accionVencida;
import 'package:directa_gg_app/screens/desbloqueo_screen.dart';
import 'package:directa_gg_app/screens/indicadores_screen.dart' show semaforo;
import 'package:directa_gg_app/screens/login_screen.dart';
import 'package:directa_gg_app/screens/registro_screen.dart';
import 'package:directa_gg_app/state/app_state.dart';
import 'package:directa_gg_app/widgets/common.dart' show MarkdownLite;

/// Respuestas guardadas del backend (test/fixtures).
String fx(String n) => File('test/fixtures/$n').readAsStringSync();

http.Response _json(String n) => http.Response.bytes(utf8.encode(fx(n)), 200, headers: {'content-type': 'application/json'});

MockClient backendSimulado() => MockClient((req) async {
      final p = req.url.path;
      if (p == '/api/agentes') return _json('agentes.json');
      if (p == '/api/documentos') return _json('documentos.json');
      if (p.startsWith('/api/analisis-completos/')) return _json('analisis.json');
      if (p.startsWith('/api/dashboard-comparar/')) return _json('comparar.json');
      if (p.startsWith('/api/dashboard/')) return _json('dashboard.json');
      if (p == '/api/memoria/cobertura') return _json('memoria.json');
      if (p.startsWith('/api/indicadores/sugeridos/')) return _json('indicadores.json');
      if (p == '/api/sugerencias/') return _json('sug.json');
      if (p == '/api/guia/preguntar') return _json('guia.json');
      if (p == '/api/consultar/') return _json('consultar.json');
      if (p.startsWith('/api/ruta-preguntas/')) return _json('ruta.json');
      if (p.startsWith('/api/preparar-reunion/') && p.endsWith('/respuestas')) return _json('preparar_resp.json');
      if (p.startsWith('/api/preparar-reunion/')) return _json('preparar.json');
      if (p == '/api/valoraciones') return _json('ok.json');
      if (p == '/api/valoraciones/resumen') return _json('valoraciones.json');
      if (p == '/api/lecciones') return _json('lecciones.json');
      if (p == '/api/memoria/perfil-tono') return _json('perfil_tono.json');
      if (p == '/api/memoria/anios') return _json('anios.json');
      if (p == '/api/memoria/sugerir') return _json('memsug.json');
      if (p == '/api/estado') return _json('estado.json');
      if (p == '/api/consultar-stream/') {
        return http.Response.bytes(utf8.encode(fx('stream.txt')), 200, headers: {'content-type': 'text/event-stream'});
      }
      return http.Response('{"ok":false,"error":"no simulado"}', 404);
    });

/// Tamaños de celular en vertical que debe soportar la app (dp).
const tamanos = [Size(360, 640), Size(430, 932)];

/// Tamaño de texto del sistema más grande que debe soportar la app sin desbordes.
const textoSistema = 1.3;

void main() {
  test('severidad y semáforo siguen las reglas del backend', () {
    expect(normSev('Crítica'), 'crítica');
    expect(normSev('ALTA'), 'alta');
    expect(normSev('crítica|alta|media|baja'), 'media');
    expect(semaforo(90, 75, 55, 'mayor'), 'verde');
    expect(semaforo(60, 75, 55, 'mayor'), 'amarillo');
    expect(semaforo(3, 0, 2, 'menor'), 'rojo');
    expect(semaforo(null, 1, 2, 'mayor'), 'sin_dato');
  });

  test('el chat lee el streaming SSE del backend', () async {
    final api = Api('http://x', client: backendSimulado());
    final partes = await api.sse('/api/consultar-stream/', {'pregunta': 'p', 'document_id': 'd'}).toList();
    final texto = partes.where((m) => m['chunk'] != null).map((m) => m['chunk']).join();
    expect(texto, startsWith('**Respuesta**'));
    expect(partes.any((m) => m['fuentes'] is List), isTrue);
    // El sello del verificador llega después de la respuesta, sin hacer esperar al gerente.
    final iVerif = partes.indexWhere((m) => m['verificacion'] is Map);
    expect(partes.indexWhere((m) => m['verificando'] == true), lessThan(iVerif));
    expect((partes[iVerif]['verificacion'] as Map)['estado'], 'verificada');
  });

  test('cada llamada al backend lleva el token de la sesión', () async {
    final vistos = <String, String?>{};
    final cliente = MockClient((req) async {
      vistos['${req.method} ${req.url.path}'] = req.headers['authorization'];
      return http.Response('{"ok":true}', 200, headers: {'content-type': 'application/json'});
    });
    final api = Api('http://x', client: cliente, token: () async => 'abc123');
    await api.getJson('/api/documentos');
    await api.postJson('/api/memoria/pdf', {'docs': 'd'});
    await api.postForm('/api/sugerencias/', {'document_id': 'd'});
    await api.delete('/api/documentos/d');
    await api.sse('/api/consultar-stream/', {'document_id': 'd'}).toList();
    expect(vistos.length, 5);
    expect(vistos.values.toSet(), {'Bearer abc123'});
    // Sin sesión (token null) no se envía la cabecera.
    final sin = Api('http://x', client: cliente, token: () async => null);
    await sin.getJson('/api/agentes');
    expect(vistos['GET /api/agentes'], isNull);
  });

  test('si el servidor responde 401 la app pide volver a entrar', () async {
    final api = Api('http://x', client: MockClient((_) async => http.Response('{"ok":false}', 401)));
    expect(() => api.getJson('/api/documentos'), throwsA(predicate((e) => '$e'.contains('vuelve a entrar'))));
  });

  test('los errores técnicos se muestran como mensajes simples', () {
    expect(mensajeAmigable('Exception: Traceback (most recent call last): KeyError: x'), mensajeGenerico);
    expect(mensajeAmigable('No se pudo generar el PDF: HTTP 500 Internal Server Error'),
        'No se pudo generar el PDF. Intenta nuevamente en unos segundos.');
    expect(mensajeAmigable('SocketException: Failed host lookup: capstone.onrender.com'), mensajeGenerico);
    expect(mensajeAmigable("APIError {'code': 'PGRST116'}"), mensajeGenerico);
    expect(mensajeAmigable('Todos los proveedores LLM fallaron: groq: 429'), mensajeGenerico);
    // Los mensajes ya pensados para el usuario se conservan (sin el prefijo DIRECTA:).
    expect(mensajeAmigable('DIRECTA: Tu RUT no es válido. Revisa el dígito verificador.'),
        'Tu RUT no es válido. Revisa el dígito verificador.');
    expect(mensajeAmigable('Indica el año de la memoria.'), 'Indica el año de la memoria.');
  });

  test('un error del servidor llega a la pantalla sin detalles técnicos', () async {
    final api = Api('http://x', client: MockClient((_) async => http.Response(
        '{"ok":false,"error":"Gemini HTTP 400: {\\"error\\": {\\"code\\": 400}}"}', 200,
        headers: {'content-type': 'application/json'})));
    final r = await api.getJson('/api/dashboard/d') as Map;
    expect(r['error'], mensajeGenerico);
    final caido = Api('http://x', client: MockClient((_) async => throw Exception('connection refused')));
    expect(() => caido.getJson('/api/documentos'), throwsA(predicate((e) => '$e' == mensajeSinConexion)));
  });

  test('las 14 rutas de preguntas guía tienen 6 preguntas en tres niveles', () {
    final d = jsonDecode(fx('agentes.json')) as Map;
    final agentes = [for (final a in d['agentes'] as List) if (a['tipo'] != 'general') a];
    expect(agentes.length, 14);
    var total = 0;
    for (final a in agentes) {
      final guia = a['preguntas_guia'] as List;
      total += guia.length;
      for (final n in ['situacion', 'profundizacion', 'directorio']) {
        expect(guia.where((q) => q['nivel'] == n).length, 2, reason: '${a['clave']} $n');
      }
    }
    expect(total, 84);
  });

  test('una acción vence si pasó su fecha y no está completada', () {
    final hoy = DateTime(2026, 12, 2);
    expect(accionVencida({'estado': 'pendiente', 'fecha': '2026-12-01'}, hoy), isTrue);
    expect(accionVencida({'estado': 'curso', 'fecha': '2026-12-01'}, hoy), isTrue);
    expect(accionVencida({'estado': 'hecho', 'fecha': '2026-12-01'}, hoy), isFalse, reason: 'completada no vence');
    expect(accionVencida({'estado': 'pendiente', 'fecha': '2026-12-02'}, hoy), isFalse, reason: 'vence el mismo día al terminar');
    expect(accionVencida({'estado': 'pendiente', 'fecha': ''}, hoy), isFalse, reason: 'sin fecha no se inventa');
  });

  test('urgencia y plazo: sin dato se muestra "No determinado"', () {
    expect(etiquetaUrgencia('inmediata'), 'Inmediata');
    expect(etiquetaUrgencia(null), 'No determinada');
    expect(etiquetaUrgencia('no_determinada'), 'No determinada');
    expect(etiquetaPlazo('corto'), 'Corto plazo');
    expect(etiquetaPlazo(null), 'No determinado');
  });

  group('alertas de riesgo al terminar el análisis', () {
    Map<String, Map<String, dynamic>> analisisCon(List<String> severidades) => {
          'financiero': {'senales': [for (final s in severidades) {'titulo': 'Señal', 'severidad': s}]},
        };

    test('el mensaje cuenta las señales críticas y altas', () {
      final m = mensajeRiesgos('Informe Financiero Q3', analisisCon(['crítica', 'crítica', 'crítica', 'alta', 'alta', 'media']))!;
      expect(m.titulo, 'Análisis completado: Informe Financiero Q3');
      expect(m.texto, startsWith('Se detectaron 3 señales críticas y 2 altas que requieren revisión.'));
      expect(mensajeRiesgos('X', analisisCon(['crítica']))!.texto, startsWith('Se detectó 1 señal crítica que requiere revisión.'));
      expect(mensajeRiesgos('X', analisisCon(['alta', 'alta']))!.texto, startsWith('Se detectaron 2 señales altas'));
    });

    test('sin riesgos relevantes no hay alerta (las contradichas ya vienen bajadas a baja)', () {
      expect(mensajeRiesgos('X', analisisCon(['media', 'baja', 'baja'])), isNull);
      expect(mensajeRiesgos('X', null), isNull);
    });

    test('se avisa una sola vez por documento y abre el análisis', () async {
      SharedPreferences.setMockInitialValues({});
      final store = await Store.open();
      final st = AppState(store, client: backendSimulado());
      final llamados = <MethodCall>[];
      const canal = MethodChannel('directa/notif');
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(canal, (c) async {
        llamados.add(c);
        return null;
      });
      debugDefaultTargetPlatformOverride = TargetPlatform.android;
      try {
        st.docActivo = 'doc-q3';
        st.analisis = analisisCon(['crítica', 'alta']);
        await st.avisarRiesgos('doc-q3', 'Informe Q3');
        await st.avisarRiesgos('doc-q3', 'Informe Q3');
        final riesgos = llamados.where((c) => c.method == 'riesgo').toList();
        expect(riesgos, hasLength(1), reason: 'sin duplicados');
        final args = Map<String, dynamic>.from(riesgos.single.arguments as Map);
        expect(args['titulo'], 'Análisis completado: Informe Q3');
        expect(args['destino'], 'analisis');
        // Otro documento sin riesgos: nada.
        st.docActivo = 'doc-sin-riesgos';
        st.analisis = analisisCon(['baja']);
        await st.avisarRiesgos('doc-sin-riesgos', 'Otro');
        expect(llamados.where((c) => c.method == 'riesgo'), hasLength(1));
        // Tocar la alerta lleva a los hallazgos del análisis.
        st.tab = 0;
        Notificaciones.alAbrir = (d) {
          if (d == 'analisis') st.go('resultados');
        };
        Notificaciones.alAbrir!('analisis');
        expect(AppState.tabs[st.tab], 'analisis');
        expect(st.analisisPestana, 0);
      } finally {
        debugDefaultTargetPlatformOverride = null;
        TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger.setMockMethodCallHandler(canal, null);
        Notificaciones.alAbrir = null;
      }
    });
  });

  group('protección con huella o bloqueo del teléfono', () {
    late _AutenticadorFalso falso;
    late Store cuenta;
    var salio = false;
    var ahora = DateTime(2026, 12, 1, 9);

    setUp(() async {
      SharedPreferences.setMockInitialValues({});
      cuenta = (await Store.open()).forUser('usuario-1');
      falso = _AutenticadorFalso();
      Desbloqueo.autenticador = falso;
      ahora = DateTime(2026, 12, 1, 9);
      Desbloqueo.ahora = () => ahora;
      salio = false;
    });

    tearDown(() {
      Desbloqueo.autenticador = AutenticadorDelTelefono();
      Desbloqueo.ahora = DateTime.now;
    });

    Widget app({bool alInicio = true}) => ProteccionSesion(
          store: cuenta,
          bloquearAlInicio: alInicio,
          alUsarContrasena: () async => salio = true,
          child: const MaterialApp(home: Scaffold(body: Text('Contenido de la app'))),
        );

    testWidgets('sin activarla no se pide nada', (tester) async {
      await tester.pumpWidget(app());
      await tester.pump();
      expect(find.text('Contenido de la app'), findsOneWidget);
      expect(falso.pedidos, 0);
    });

    testWidgets('al reabrir con la sesión guardada pide la huella y luego muestra la app', (tester) async {
      await Desbloqueo.guardar(cuenta, true);
      await tester.pumpWidget(app());
      await tester.pump();
      await tester.pump();
      expect(falso.pedidos, 1);
      expect(find.text('Contenido de la app'), findsOneWidget, reason: 'la huella fue correcta');
      expect(find.text('DIRECTA está protegida'), findsNothing);
    });

    testWidgets('justo después de entrar con la contraseña no se vuelve a pedir', (tester) async {
      await Desbloqueo.guardar(cuenta, true);
      await tester.pumpWidget(app(alInicio: false));
      await tester.pump();
      expect(falso.pedidos, 0);
      expect(find.text('Contenido de la app'), findsOneWidget);
    });

    testWidgets('si la huella falla, la app sigue tapada y se puede entrar con la contraseña', (tester) async {
      await Desbloqueo.guardar(cuenta, true);
      falso.resultado = ResultadoDesbloqueo.cancelado;
      await tester.pumpWidget(app());
      await tester.pump();
      await tester.pump();
      expect(find.text('Contenido de la app'), findsNothing);
      expect(find.textContaining('No pudimos confirmar que eres tú'), findsOneWidget);
      // Reintentar con la huella correcta.
      falso.resultado = ResultadoDesbloqueo.ok;
      await tester.tap(find.text('Desbloquear'));
      await tester.pump();
      await tester.pump();
      expect(find.text('Contenido de la app'), findsOneWidget);
      expect(falso.pedidos, 2);
    });

    testWidgets('usar la contraseña cierra la sesión', (tester) async {
      await Desbloqueo.guardar(cuenta, true);
      falso.resultado = ResultadoDesbloqueo.cancelado;
      await tester.pumpWidget(app());
      await tester.pump();
      await tester.pump();
      await tester.tap(find.text('Usar mi correo y contraseña'));
      await tester.pump();
      expect(salio, isTrue);
      expect(Desbloqueo.activo(cuenta), isTrue, reason: 'el teléfono sí tiene bloqueo: la preferencia se mantiene');
    });

    testWidgets('si el teléfono ya no tiene huella ni bloqueo, pide la contraseña y apaga la opción', (tester) async {
      await Desbloqueo.guardar(cuenta, true);
      falso
        ..hayBloqueo = false
        ..resultado = ResultadoDesbloqueo.noDisponible;
      await tester.pumpWidget(app());
      await tester.pump();
      await tester.pump();
      expect(find.textContaining('ya no tiene huella ni bloqueo'), findsOneWidget);
      expect(find.text('Desbloquear'), findsNothing);
      await tester.tap(find.text('Usar mi correo y contraseña'));
      await tester.pump();
      expect(salio, isTrue);
      expect(Desbloqueo.activo(cuenta), isFalse);
    });

    testWidgets('al volver después de 5 minutos se pide; antes, no', (tester) async {
      await Desbloqueo.guardar(cuenta, true);
      await tester.pumpWidget(app(alInicio: false));
      await tester.pump();
      Future<void> fondo(Duration cuanto) async {
        tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
        tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
        tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
        ahora = ahora.add(cuanto);
        tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.hidden);
        tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
        tester.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
        await tester.pump();
        await tester.pump();
      }

      await fondo(const Duration(minutes: 1));
      expect(falso.pedidos, 0, reason: 'una pausa corta no bloquea');
      falso.resultado = ResultadoDesbloqueo.cancelado;
      await fondo(const Duration(minutes: Desbloqueo.minutosEnSegundoPlano));
      expect(falso.pedidos, 1);
      expect(find.text('DIRECTA está protegida'), findsOneWidget);
      expect(find.text('Contenido de la app'), findsNothing);
    });

    testWidgets('en Ajustes se activa solo después de confirmar con la huella', (tester) async {
      SharedPreferences.setMockInitialValues({Store.kFont: 1.0});
      final store = await Store.open();
      final st = AppState(store, client: backendSimulado());
      await tester.pumpWidget(ChangeNotifierProvider.value(
        value: st,
        child: MaterialApp(
            theme: AppTheme.build(Brightness.light),
            home: const Scaffold(body: SingleChildScrollView(child: AjustesScreen()))),
      ));
      await tester.pump();
      final interruptor = find.widgetWithText(SwitchListTile, 'Pedir huella o bloqueo del teléfono');
      await tester.ensureVisible(interruptor);
      // Teléfono sin bloqueo de pantalla: no se activa.
      falso.hayBloqueo = false;
      await tester.tap(interruptor);
      await tester.pump();
      expect(Desbloqueo.activo(store), isFalse);
      expect(falso.pedidos, 0);
      // Con bloqueo y huella correcta: se activa.
      falso.hayBloqueo = true;
      await tester.tap(interruptor);
      await tester.pump();
      await tester.pump();
      expect(falso.pedidos, 1);
      expect(Desbloqueo.activo(store), isTrue);
      // Y se puede desactivar.
      await tester.tap(interruptor);
      await tester.pump();
      expect(Desbloqueo.activo(store), isFalse);
      await tester.pump(const Duration(seconds: 5));
    });
  });

  for (final tam in tamanos) {
    final nombre = '${tam.width.toInt()}x${tam.height.toInt()}';

    testWidgets('login y registro caben con el teclado abierto ($nombre, texto ${textoSistema}x)', (tester) async {
      await _enCelular(tester, tam, () async {
        for (final pantalla in const [LoginScreen(), RegistroScreen()]) {
          _paso('${pantalla.runtimeType} $nombre');
          await tester.pumpWidget(MaterialApp(theme: AppTheme.build(Brightness.light), home: pantalla));
          await _esperar(tester, 2);
          // Teclado abierto: unos 300 dp desde abajo.
          tester.view.viewInsets = FakeViewPadding(bottom: 300 * tester.view.devicePixelRatio);
          await _esperar(tester, 2);
          tester.view.resetViewInsets();
          await _esperar(tester, 2);
          expect(find.textContaining('demo'), findsNothing);
          expect(find.textContaining('ervidor'), findsNothing, reason: 'el login no muestra el estado del servidor');
        }
      });
    }, timeout: const Timeout(Duration(minutes: 2)));

    testWidgets('las respuestas muestran tablas, títulos y listas sin desbordes ($nombre, texto ${textoSistema}x)', (tester) async {
      await _enCelular(tester, tam, () async {
        const texto = '## Resultados del trimestre\n'
            'Tabla: Ventas por región (página 4)\n'
            '| Región | 2025 | 2026 |\n| --- | ---: | ---: |\n| Norte | \$1.200 millones | \$1.450 millones |\n| Sur | \$800 millones | \$760 millones |\n'
            '---\n'
            'Tabla: Indicadores financieros\n'
            '| Indicador | 2024 | 2025 | 2026 | Variación |\n|---|---|---|---|---|\n| Margen EBITDA | 18% | 17% | 15% | -3 pp |\n'
            '- El **margen** cae dos años seguidos.\n1. Revisar costos del Sur.';
        await tester.pumpWidget(MaterialApp(
            theme: AppTheme.build(Brightness.light),
            home: const Scaffold(body: SingleChildScrollView(padding: EdgeInsets.all(16), child: MarkdownLite(texto)))));
        await _esperar(tester, 2);
        expect(find.byType(Table), findsOneWidget, reason: 'la tabla de 3 columnas se muestra como tabla');
        expect(find.textContaining('Norte'), findsOneWidget);
        expect(find.textContaining('1.450 millones'), findsOneWidget);
        expect(find.textContaining('Margen EBITDA'), findsOneWidget, reason: 'la tabla ancha se muestra por filas');
        expect(find.textContaining('Variación: '), findsOneWidget);
        expect(find.textContaining('Resultados del trimestre'), findsOneWidget);
        expect(find.textContaining('| ---'), findsNothing);
        expect(find.textContaining('##'), findsNothing);
      });
    });

    testWidgets('recorre todas las pantallas con datos del backend ($nombre, texto ${textoSistema}x)', (tester) async {
      SharedPreferences.setMockInitialValues({Store.kFont: 1.0});
      final store = await Store.open();
      await _enCelular(tester, tam, () => _recorrido(tester, store));
    }, timeout: const Timeout(Duration(minutes: 4)));
  }
}

/// Sistema operativo simulado para la huella o el bloqueo del teléfono.
class _AutenticadorFalso implements Autenticador {
  bool hayBloqueo = true;
  ResultadoDesbloqueo resultado = ResultadoDesbloqueo.ok;
  int pedidos = 0;

  @override
  Future<bool> disponible() async => hayBloqueo;

  @override
  Future<bool> tieneBiometria() async => hayBloqueo;

  @override
  Future<ResultadoDesbloqueo> autenticar(String motivo) async {
    pedidos++;
    return hayBloqueo ? resultado : ResultadoDesbloqueo.noDisponible;
  }
}

/// Errores de dibujo de la prueba en curso (por ejemplo un "RenderFlex overflowed").
final _errores = <String>[];

void _paso(String texto) => debugPrint('· $texto');

void _sinErrores(String donde) {
  if (_errores.isNotEmpty) {
    final detalle = _errores.join('\n---\n');
    _errores.clear();
    fail('errores de dibujo en $donde:\n$detalle');
  }
}

/// Fija el tamaño del celular y el texto del sistema, junta los errores de dibujo y
/// deja todo como estaba antes de terminar (aunque la prueba falle).
Future<void> _enCelular(WidgetTester tester, Size tam, Future<void> Function() cuerpo) async {
  tester.view.devicePixelRatio = 3;
  tester.view.physicalSize = tam * 3;
  tester.platformDispatcher.textScaleFactorTestValue = textoSistema;
  _errores.clear();
  final original = FlutterError.onError;
  FlutterError.onError = (d) => _errores.add(d.toString().split('\n').take(14).join('\n'));
  try {
    await cuerpo();
    _sinErrores('el final');
  } finally {
    FlutterError.onError = original;
    tester.view.reset();
    tester.platformDispatcher.clearTextScaleFactorTestValue();
  }
}

Future<void> _esperar(WidgetTester tester, [int veces = 6]) async {
  for (var i = 0; i < veces; i++) {
    await tester.pump(const Duration(milliseconds: 200));
  }
}

Future<void> _recorrido(WidgetTester tester, Store store) async {
  await tester.pumpWidget(ChangeNotifierProvider(
    create: (_) => AppState(store, client: backendSimulado())..init(),
    child: const AppConSesion(),
  ));
  await _esperar(tester, 10);
  expect(find.text('Hola, Gerencia'), findsWidgets);
  expect(find.text('Memoria_Anual_2024_Andes.pdf'), findsWidgets);
  expect(find.byType(NavigationRail), findsNothing);
  expect(find.byType(NavigationBar), findsOneWidget);
  _sinErrores('errores en Inicio');

  Future<void> tab(String label) async {
    await tester.tap(find.descendant(of: find.byType(NavigationBar), matching: find.text(label)));
    await _esperar(tester);
  }

  final st = tester.element(find.byType(Scaffold).first).read<AppState>();

  // Análisis: hallazgos
  _paso('Análisis');
  await tab('Análisis');
  expect(find.textContaining('señales graves revisadas por el verificador'), findsOneWidget);
  final pestanaSenales = find.textContaining('Señales (');
  await tester.ensureVisible(pestanaSenales);
  await tester.tap(pestanaSenales);
  await _esperar(tester, 2);
  expect(find.textContaining('Dependencia de proveedor único'), findsWidgets);
  _sinErrores('errores en Hallazgos');

  // Análisis: chat con el teclado abierto
  _paso('Chat');
  // Barra de Análisis: Hallazgos · Guía · Chat.
  await tester.tap(find.widgetWithText(TextButton, 'Guía'));
  await _esperar(tester);
  await tester.tap(find.widgetWithText(TextButton, 'Chat'));
  await _esperar(tester, 2);
  await tester.enterText(find.byType(TextField).last, '¿Qué riesgo tiene TechniPart?');
  tester.view.viewInsets = FakeViewPadding(bottom: 300 * tester.view.devicePixelRatio);
  await _esperar(tester, 2);
  // El campo de texto y el botón de enviar quedan sobre el teclado.
  final tecladoArriba = tester.view.physicalSize.height / tester.view.devicePixelRatio - 300;
  expect(tester.getRect(find.byTooltip('Enviar pregunta')).bottom, lessThanOrEqualTo(tecladoArriba));
  expect(tester.getRect(find.byType(TextField).last).bottom, lessThanOrEqualTo(tecladoArriba));
  await tester.tap(find.byTooltip('Enviar pregunta'));
  await _esperar(tester, 10);
  tester.view.resetViewInsets();
  await _esperar(tester, 2);
  expect(find.textContaining('fragmentos revisados', findRichText: true), findsWidgets);
  expect(find.text('Verificada'), findsOneWidget);
  await tester.tap(find.text('Verificada'));
  await _esperar(tester, 4);
  expect(find.textContaining('No comprueba que el documento sea cierto'), findsOneWidget);
  Navigator.of(tester.element(find.textContaining('No comprueba que el documento sea cierto'))).pop();
  await _esperar(tester, 4);
  st.cambiarAgente('operaciones');
  await _esperar(tester);
  _sinErrores('errores en el chat');

  // Asistente flotante desde Inicio
  _paso('Asistente');
  await tab('Inicio');
  await tester.tap(find.byTooltip('Asistente: ayuda y preguntas al documento'));
  await _esperar(tester);
  expect(find.text('Preguntar al documento'), findsOneWidget);
  final hoja = find.descendant(of: find.byType(BottomSheet), matching: find.byType(Scrollable)).first;
  await tester.scrollUntilVisible(find.text('¿De qué trata el documento?'), 120, scrollable: hoja);
  await tester.tap(find.text('¿De qué trata el documento?').last);
  await _esperar(tester, 8);
  expect(find.text('Llevar al chat'), findsOneWidget);
  await tester.tap(find.text('Ayuda de la app'));
  await _esperar(tester, 4);
  await tester.scrollUntilVisible(find.text('¿Cómo preparo mi reunión?'), 120,
      scrollable: find.descendant(of: find.byType(BottomSheet), matching: find.byType(Scrollable)).first);
  await tester.tap(find.text('¿Cómo preparo mi reunión?'));
  await _esperar(tester);
  expect(find.textContaining('verificador distinto', findRichText: true), findsOneWidget);
  _sinErrores('errores en el asistente');
  await tester.tap(find.byTooltip('Cerrar'));
  await _esperar(tester);

  // Pestañas principales
  for (final (label, titulo) in const [
    ('Memoria', '¿Qué quieres hacer?'),
    ('Gestión', 'Informe del directorio'),
    ('Más', 'Tu cuenta, contraseña, tema'),
  ]) {
    _paso(label);
    await tab(label);
    expect(find.textContaining(titulo, findRichText: true), findsWidgets, reason: label);
    if (label == 'Más') {
      // "Comparar con competencia" queda oculta hasta que exista el análisis con fuentes públicas.
      expect(find.text('Comparar con competencia'), findsNothing);
    }
    _sinErrores('errores en $label');
  }
  await tab('Memoria');
  for (final (pestana, texto) in const [
    ('2 · Estilo', 'MEMORIAS ANTERIORES PARA APRENDER EL TONO'),
    ('3 · Crear memoria', '¿QUÉ MEMORIA QUIERES PREPARAR?'),
    ('1 · Fuentes y avance', 'COBERTURA NCG 461'),
  ]) {
    _paso('Memoria · $pestana');
    await tester.ensureVisible(find.text(pestana));
    await tester.tap(find.text(pestana));
    await _esperar(tester, 8);
    expect(find.textContaining(texto, findRichText: true), findsWidgets, reason: pestana);
    _sinErrores('errores en Memoria · $pestana');
  }

  // Pantallas secundarias (se abren desde Más y Gestión)
  for (final (id, titulo) in const [
    ('documentos', 'DOCUMENTOS CARGADOS (2)'),
    ('archivos', 'Archivos descargados'),
    ('preparar', 'Revisa las preguntas clave'),
    ('informe', 'Contenido del informe'),
    ('dashboard', 'PREPARACIÓN GLOBAL'),
    ('diagnosticos', 'Detalle del análisis'),
    ('indicadores', 'KPI — ¿Cómo vamos?'),
    ('aprendizaje', 'POR REVISAR'),
    ('ajustes', 'Cambiar contraseña'),
  ]) {
    _paso(id);
    st.go(id);
    await _esperar(tester, 10);
    expect(find.textContaining(titulo, findRichText: true), findsWidgets, reason: id);
    if (id == 'dashboard') {
      for (final (pestana, texto) in const [
        ('Señales', 'Semáforo por agente'),
        ('Plan de acción', 'Plan'),
        ('Comparar', 'Comparar'),
        ('Resumen', 'PREPARACIÓN GLOBAL'),
      ]) {
        _paso('dashboard · $pestana');
        await tester.ensureVisible(find.text(pestana).last);
        await _esperar(tester, 1);
        await tester.tap(find.text(pestana).last);
        await _esperar(tester, 6);
        expect(find.textContaining(texto, findRichText: true), findsWidgets, reason: 'dashboard · $pestana');
        _sinErrores('dashboard · $pestana');
      }
    }
    if (id == 'ajustes') {
      // Perfil de la cuenta: nombre, cargo y acciones de la cuenta (sin modo demo).
      expect(find.text('Cerrar sesión'), findsOneWidget);
      expect(find.text('Cambiar contraseña'), findsOneWidget);
      expect(find.textContaining('demo', findRichText: true), findsNothing);
      // La protección con huella es opcional y está en Ajustes; sin datos técnicos del servidor o de la IA.
      expect(find.text('Pedir huella o bloqueo del teléfono'), findsOneWidget);
      for (final tecnico in ['Servidor', 'servidor', 'Groq', 'NVIDIA', 'Gemini', 'URL']) {
        expect(find.textContaining(tecnico, findRichText: true), findsNothing, reason: 'Ajustes muestra "$tecnico"');
      }
      await tester.tap(find.text('Agregar mi nombre'));
      await _esperar(tester, 4);
      expect(find.text('Tu nombre'), findsOneWidget);
      tester.view.viewInsets = FakeViewPadding(bottom: 300 * tester.view.devicePixelRatio);
      await _esperar(tester, 2);
      _sinErrores('errores en el perfil con el teclado');
      tester.view.resetViewInsets();
      await tester.tap(find.text('Cancelar'));
      await _esperar(tester, 4);
    }
    if (id == 'preparar') {
      await tester.tap(find.text('Preguntas'));
      await _esperar(tester, 2);
      await tester.ensureVisible(find.textContaining('Sugerir respuestas (').first);
      await tester.tap(find.textContaining('Sugerir respuestas (').first);
      await _esperar(tester, 8);
      await tester.ensureVisible(find.text('Respuestas'));
      await _esperar(tester, 1);
      await tester.tap(find.text('Respuestas'));
      await _esperar(tester, 2);
      expect(find.textContaining('respuestas disponibles'), findsWidgets);
    }
    _sinErrores('errores en $id');
    Navigator.of(tester.element(find.byType(Scaffold).last)).pop();
    await _esperar(tester, 4);
  }
}
