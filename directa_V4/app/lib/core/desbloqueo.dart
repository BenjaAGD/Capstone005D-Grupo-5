/// Protección de la sesión con la huella, el rostro o el bloqueo del teléfono (PIN, patrón o clave).
///
/// - Es opcional: se activa en Ajustes después de iniciar sesión con correo y contraseña.
/// - Se pide al abrir la app con una sesión guardada y al volver tras [Desbloqueo.minutosEnSegundoPlano]
///   minutos en segundo plano; nunca al cambiar de pantalla.
/// - No guarda contraseñas, PIN ni datos biométricos: el sistema operativo verifica a la persona y la app
///   solo guarda si la protección está activada para esa cuenta.
/// - Si el teléfono no tiene huella ni bloqueo de pantalla, no se puede activar; y si se quitó después,
///   la app pide entrar de nuevo con la contraseña.
library;

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:local_auth/local_auth.dart';

import 'store.dart';

enum ResultadoDesbloqueo { ok, cancelado, noDisponible }

/// Lo que la app necesita del sistema operativo. Las pruebas usan uno simulado.
abstract class Autenticador {
  /// true si el teléfono puede verificar a la persona (huella, rostro o bloqueo de pantalla).
  Future<bool> disponible();

  /// true si además tiene huella o rostro registrados (solo cambia el texto que se muestra).
  Future<bool> tieneBiometria();

  Future<ResultadoDesbloqueo> autenticar(String motivo);
}

class AutenticadorDelTelefono implements Autenticador {
  final _auth = LocalAuthentication();

  @override
  Future<bool> disponible() async {
    if (kIsWeb) return false;
    try {
      return await _auth.isDeviceSupported();
    } catch (_) {
      return false;
    }
  }

  @override
  Future<bool> tieneBiometria() async {
    if (kIsWeb) return false;
    try {
      return await _auth.canCheckBiometrics && (await _auth.getAvailableBiometrics()).isNotEmpty;
    } catch (_) {
      return false;
    }
  }

  @override
  Future<ResultadoDesbloqueo> autenticar(String motivo) async {
    if (!await disponible()) return ResultadoDesbloqueo.noDisponible;
    try {
      // biometricOnly: false -> si la huella falla o no hay, el sistema ofrece el PIN o patrón del teléfono.
      final ok = await _auth.authenticate(localizedReason: motivo, biometricOnly: false, persistAcrossBackgrounding: true);
      return ok ? ResultadoDesbloqueo.ok : ResultadoDesbloqueo.cancelado;
    } on LocalAuthException catch (e) {
      if (e.code == LocalAuthExceptionCode.noCredentialsSet ||
          e.code == LocalAuthExceptionCode.noBiometricHardware ||
          e.code == LocalAuthExceptionCode.uiUnavailable) {
        return ResultadoDesbloqueo.noDisponible;
      }
      return ResultadoDesbloqueo.cancelado;
    } catch (_) {
      return ResultadoDesbloqueo.cancelado;
    }
  }
}

class Desbloqueo {
  Desbloqueo._();

  /// Se reemplazan en las pruebas.
  static Autenticador autenticador = AutenticadorDelTelefono();
  static DateTime Function() ahora = DateTime.now;

  static const minutosEnSegundoPlano = 5;
  static const kActivo = 'directa_bloqueo_activo';
  static const motivo = 'Confirma que eres tú para entrar a DIRECTA';

  /// [store] es el de la cuenta (Store.forUser).
  static bool activo(Store store) => !kIsWeb && store.getString(kActivo) == '1';

  static Future<void> guardar(Store store, bool activar) => store.setString(kActivo, activar ? '1' : null);
}
