import 'package:flutter/material.dart';

import '../core/desbloqueo.dart';
import '../core/store.dart';
import '../core/theme.dart';
import '../widgets/common.dart';

/// Envuelve la app con sesión. Si la persona activó la protección, pide la huella, el rostro o el
/// bloqueo del teléfono al abrir la app con una sesión guardada y al volver después de unos minutos
/// en segundo plano. La app queda montada debajo, así que al desbloquear sigue donde estaba.
class ProteccionSesion extends StatefulWidget {
  const ProteccionSesion({
    super.key,
    required this.store,
    required this.bloquearAlInicio,
    required this.alUsarContrasena,
    required this.child,
  });

  /// Store de la cuenta (Store.forUser).
  final Store store;

  /// false justo después de iniciar sesión con la contraseña (no se vuelve a pedir).
  final bool bloquearAlInicio;

  /// Cierra la sesión para entrar con correo y contraseña.
  final Future<void> Function() alUsarContrasena;
  final Widget child;

  @override
  State<ProteccionSesion> createState() => _ProteccionSesionState();
}

class _ProteccionSesionState extends State<ProteccionSesion> with WidgetsBindingObserver {
  late bool _bloqueado = widget.bloquearAlInicio && Desbloqueo.activo(widget.store);
  DateTime? _enFondoDesde;
  bool _autenticando = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState estado) {
    if (_autenticando) return; // el diálogo de la huella también pausa la app
    if (estado == AppLifecycleState.paused || estado == AppLifecycleState.hidden) {
      _enFondoDesde ??= Desbloqueo.ahora();
    } else if (estado == AppLifecycleState.resumed) {
      final desde = _enFondoDesde;
      _enFondoDesde = null;
      if (desde != null &&
          Desbloqueo.activo(widget.store) &&
          Desbloqueo.ahora().difference(desde) >= const Duration(minutes: Desbloqueo.minutosEnSegundoPlano)) {
        setState(() => _bloqueado = true);
      }
    }
  }

  void _marcarAutenticando(bool valor) => _autenticando = valor;

  @override
  Widget build(BuildContext context) {
    return Directionality(
      textDirection: TextDirection.ltr,
      child: Stack(children: [
        Offstage(offstage: _bloqueado, child: TickerMode(enabled: !_bloqueado, child: widget.child)),
        if (_bloqueado)
          Positioned.fill(
            child: MaterialApp(
              debugShowCheckedModeBanner: false,
              theme: AppTheme.build(Brightness.light),
              darkTheme: AppTheme.build(Brightness.dark),
              home: PantallaDesbloqueo(
                alAutenticar: _marcarAutenticando,
                alDesbloquear: () => setState(() => _bloqueado = false),
                alUsarContrasena: () async {
                  // Si el teléfono ya no puede verificar a la persona, se apaga la protección para no
                  // pedirla en cada apertura; la cuenta queda protegida por la contraseña.
                  if (!await Desbloqueo.autenticador.disponible()) {
                    await Desbloqueo.guardar(widget.store, false);
                  }
                  await widget.alUsarContrasena();
                },
              ),
            ),
          ),
      ]),
    );
  }
}

class PantallaDesbloqueo extends StatefulWidget {
  const PantallaDesbloqueo({
    super.key,
    required this.alDesbloquear,
    required this.alUsarContrasena,
    this.alAutenticar,
  });

  final VoidCallback alDesbloquear;
  final Future<void> Function() alUsarContrasena;
  final void Function(bool)? alAutenticar;

  @override
  State<PantallaDesbloqueo> createState() => _PantallaDesbloqueoState();
}

class _PantallaDesbloqueoState extends State<PantallaDesbloqueo> {
  bool _cargando = false;
  bool _saliendo = false;
  String? _mensaje;
  bool _noDisponible = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _desbloquear());
  }

  Future<void> _desbloquear() async {
    if (_cargando || !mounted) return;
    setState(() {
      _cargando = true;
      _mensaje = null;
    });
    widget.alAutenticar?.call(true);
    final r = await Desbloqueo.autenticador.autenticar(Desbloqueo.motivo);
    widget.alAutenticar?.call(false);
    if (!mounted) return;
    if (r == ResultadoDesbloqueo.ok) {
      widget.alDesbloquear();
      return;
    }
    setState(() {
      _cargando = false;
      _noDisponible = r == ResultadoDesbloqueo.noDisponible;
      _mensaje = _noDisponible
          ? 'Tu teléfono ya no tiene huella ni bloqueo de pantalla. Entra con tu correo y contraseña.'
          : 'No pudimos confirmar que eres tú. Inténtalo de nuevo o entra con tu contraseña.';
    });
  }

  Future<void> _usarContrasena() async {
    setState(() => _saliendo = true);
    try {
      await widget.alUsarContrasena();
    } finally {
      if (mounted) setState(() => _saliendo = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = context.c;
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                Icon(Icons.lock_outline, size: 56, color: c.accentText),
                const SizedBox(height: 16),
                const Text('DIRECTA está protegida',
                    textAlign: TextAlign.center, style: TextStyle(fontSize: Fs.xxl, fontWeight: FontWeight.w800)),
                const SizedBox(height: 8),
                Text('Usa tu huella, tu rostro o el bloqueo de tu teléfono para continuar.',
                    textAlign: TextAlign.center, style: TextStyle(fontSize: Fs.body, color: c.text2, height: 1.4)),
                if (_mensaje != null) ...[
                  const SizedBox(height: 16),
                  Text(_mensaje!, textAlign: TextAlign.center, style: TextStyle(fontSize: Fs.body, color: c.crit, height: 1.4)),
                ],
                const SizedBox(height: 24),
                if (!_noDisponible)
                  GgButton('Desbloquear', icon: Icons.fingerprint, expand: true, loading: _cargando, onTap: _desbloquear),
                const SizedBox(height: 8),
                TextButton(
                  onPressed: _saliendo ? null : _usarContrasena,
                  style: TextButton.styleFrom(minimumSize: const Size.fromHeight(48)),
                  child: const Text('Usar mi correo y contraseña', style: TextStyle(fontSize: Fs.body)),
                ),
              ]),
            ),
          ),
        ),
      ),
    );
  }
}
