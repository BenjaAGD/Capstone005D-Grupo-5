import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'package:supabase_flutter/supabase_flutter.dart';

import '../core/desbloqueo.dart';
import '../core/rut.dart';
import '../core/theme.dart';
import '../core/usuario.dart';
import '../state/app_state.dart';
import '../widgets/common.dart';

/// Ajustes del gerente: su perfil, la contraseña y la apariencia. Sin datos técnicos
/// (eso queda en los registros del backend).
class AjustesScreen extends StatefulWidget {
  const AjustesScreen({super.key});
  @override
  State<AjustesScreen> createState() => _AjustesScreenState();
}

class _AjustesScreenState extends State<AjustesScreen> {
  /// Correo de la sesión actual (null si Supabase aún no está listo).
  String? _correoActual() {
    try {
      return Supabase.instance.client.auth.currentUser?.email;
    } catch (_) {
      return null;
    }
  }

  Future<void> _cerrarSesion() async {
    try {
      await Supabase.instance.client.auth.signOut();
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('No se pudo cerrar sesión. Inténtalo nuevamente.')),
        );
      }
    }
  }

  /// Cambiar contraseña: se manda un enlace al correo para confirmar que es la persona.
  Future<void> _cambiarClave() async {
    final ok = await showModalBottomSheet<bool>(
      context: context,
      showDragHandle: true,
      builder: (ctx) => SafeArea(
        child: Padding(
          padding: const EdgeInsets.fromLTRB(22, 0, 22, 18),
          child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            const Text('Cambiar contraseña', style: TextStyle(fontSize: Fs.xl, fontWeight: FontWeight.w800)),
            const SizedBox(height: 8),
            Text.rich(TextSpan(style: TextStyle(fontSize: Fs.md, height: 1.5, color: context.c.text2), children: [
              const TextSpan(text: 'Por seguridad te enviaremos un enlace a '),
              TextSpan(text: UsuarioActual.correoOculto, style: const TextStyle(fontWeight: FontWeight.w700)),
              const TextSpan(text: '. Ábrelo desde este celular y elige tu nueva contraseña.'),
            ])),
            const SizedBox(height: 16),
            FilledButton(onPressed: () => Navigator.pop(ctx, true), child: const Padding(
              padding: EdgeInsets.symmetric(vertical: 12), child: Text('Enviar enlace a mi correo'))),
            TextButton(onPressed: () => Navigator.pop(ctx, false), child: const Text('Cancelar')),
          ]),
        ),
      ),
    );
    if (ok != true || !mounted) return;
    final st = context.read<AppState>();
    try {
      await UsuarioActual.enviarEnlaceClave();
      st.toast('Enlace enviado. Revisa tu correo (y la carpeta spam).');
    } on AuthException catch (e) {
      st.toast(e.statusCode == '429' || (e.code ?? '').startsWith('over_')
          ? 'Ya enviamos un enlace hace poco. Espera un minuto y vuelve a intentar.'
          : 'No se pudo enviar el enlace. Intenta nuevamente en unos segundos.', err: true);
    } catch (_) {
      st.toast('No se pudo enviar el enlace. Revisa tu conexión.', err: true);
    }
  }

  Future<void> _editarPerfil() async {
    final nombre = TextEditingController(text: UsuarioActual.tieneNombre ? UsuarioActual.nombre : '');
    final ok = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      showDragHandle: true,
      useSafeArea: true,
      builder: (ctx) => Padding(
        padding: EdgeInsets.fromLTRB(22, 0, 22, 18 + MediaQuery.viewInsetsOf(ctx).bottom),
        child: SingleChildScrollView(
          child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            const Text('Tu nombre', style: TextStyle(fontSize: Fs.xl, fontWeight: FontWeight.w800)),
            const SizedBox(height: 12),
            TextField(
              controller: nombre,
              textCapitalization: TextCapitalization.words,
              keyboardType: TextInputType.name,
              textInputAction: TextInputAction.done,
              autofillHints: const [AutofillHints.name],
              scrollPadding: const EdgeInsets.only(bottom: 120),
              onSubmitted: (_) => Navigator.pop(ctx, true),
              decoration: const InputDecoration(labelText: 'Nombre y apellido'),
            ),
            const SizedBox(height: 16),
            GgButton('Guardar', expand: true, onTap: () => Navigator.pop(ctx, true)),
            const SizedBox(height: 8),
            GgButton('Cancelar', ghost: true, expand: true, onTap: () => Navigator.pop(ctx, false)),
          ]),
        ),
      ),
    );
    if (ok != true || !mounted) return;
    final st = context.read<AppState>();
    if (nombre.text.trim().isEmpty) {
      st.toast('Escribe tu nombre', err: true);
      return;
    }
    try {
      await UsuarioActual.guardar(nombre: nombre.text);
      if (mounted) setState(() {});
      st.toast('Perfil actualizado');
    } catch (_) {
      st.toast('No se pudo guardar el perfil. Revisa tu conexión.', err: true);
    }
  }

  bool _cambiandoBloqueo = false;

  /// Activa o desactiva la protección. Para activarla, primero se confirma una vez con la huella o el
  /// bloqueo del teléfono (así se sabe que funciona en este equipo).
  Future<void> _cambiarBloqueo(AppState st, bool activar) async {
    if (!activar) {
      await Desbloqueo.guardar(st.store, false);
      if (mounted) setState(() {});
      st.toast('Listo: DIRECTA ya no pedirá la huella al abrir.');
      return;
    }
    setState(() => _cambiandoBloqueo = true);
    try {
      if (!await Desbloqueo.autenticador.disponible()) {
        st.toast('Tu teléfono no tiene huella ni bloqueo de pantalla. Configúralo en los ajustes del teléfono para usar esta opción.',
            err: true);
        return;
      }
      final r = await Desbloqueo.autenticador.autenticar('Confirma que eres tú para proteger DIRECTA');
      if (r == ResultadoDesbloqueo.ok) {
        await Desbloqueo.guardar(st.store, true);
        st.toast('Listo: DIRECTA pedirá tu huella o el bloqueo del teléfono al abrir.');
      } else {
        st.toast('No se activó: no pudimos confirmar que eres tú.', err: true);
      }
    } finally {
      if (mounted) setState(() => _cambiandoBloqueo = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final c = context.c;
    final st = context.watch<AppState>();
    final correo = _correoActual();

    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
      GgCard(
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Row(children: [
            CircleAvatar(
              radius: 24,
              backgroundColor: c.accentSoft,
              child: UsuarioActual.iniciales.isEmpty
                  ? Icon(Icons.person_outline_rounded, color: c.accentText)
                  : Text(UsuarioActual.iniciales, style: TextStyle(fontWeight: FontWeight.w800, fontSize: Fs.reading, color: c.accentText)),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(UsuarioActual.nombre,
                    maxLines: 2, overflow: TextOverflow.ellipsis, style: const TextStyle(fontWeight: FontWeight.w800, fontSize: Fs.lg)),
                if (UsuarioActual.cargo.isNotEmpty || UsuarioActual.empresa.isNotEmpty) ...[
                  const SizedBox(height: 2),
                  Text([UsuarioActual.cargo, UsuarioActual.empresa].where((x) => x.isNotEmpty).join(' · '),
                      maxLines: 2, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: Fs.md, color: c.text2, fontWeight: FontWeight.w600)),
                ],
                const SizedBox(height: 2),
                Text(correo ?? 'Sesión iniciada', maxLines: 1, overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: Fs.sm, color: c.text3)),
              ]),
            ),
          ]),
          if (UsuarioActual.rut.isNotEmpty) ...[
            const SizedBox(height: 12),
            Wrap(spacing: 8, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
              Row(mainAxisSize: MainAxisSize.min, children: [
                Icon(Icons.badge_outlined, size: 18, color: c.text3),
                const SizedBox(width: 8),
                Text('RUT ${UsuarioActual.rut}', style: const TextStyle(fontSize: Fs.md, fontWeight: FontWeight.w600)),
              ]),
              if (Rut.esValido(UsuarioActual.rut))
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                  decoration: BoxDecoration(
                    color: const Color(0xFF2E9E5B).withValues(alpha: .12),
                    borderRadius: BorderRadius.circular(20),
                  ),
                  child: const Row(mainAxisSize: MainAxisSize.min, children: [
                    Icon(Icons.check_circle_outline, size: 14, color: Color(0xFF2E9E5B)),
                    SizedBox(width: 4),
                    // Solo significa que el dígito verificador del RUT cuadra; no prueba que sea de la persona.
                    Text('RUT válido', style: TextStyle(fontSize: Fs.sm, fontWeight: FontWeight.w700, color: Color(0xFF2E9E5B))),
                  ]),
                ),
            ]),
            if (UsuarioActual.rutEmpresa.isNotEmpty) ...[
              const SizedBox(height: 6),
              Row(children: [
                Icon(Icons.business_outlined, size: 18, color: c.text3),
                const SizedBox(width: 8),
                Expanded(
                  child: Text('${UsuarioActual.empresa.isEmpty ? 'Empresa' : UsuarioActual.empresa} · RUT ${UsuarioActual.rutEmpresa}',
                      maxLines: 2, overflow: TextOverflow.ellipsis, style: TextStyle(fontSize: Fs.md, color: c.text2)),
                ),
              ]),
            ],
          ],
          const SizedBox(height: 16),
          GgButton(UsuarioActual.tieneNombre ? 'Editar nombre' : 'Agregar mi nombre', ghost: true, expand: true, icon: Icons.edit_outlined, onTap: _editarPerfil),
          const SizedBox(height: 8),
          GgButton('Cambiar contraseña', ghost: true, expand: true, icon: Icons.lock_outline_rounded, onTap: _cambiarClave),
          const SizedBox(height: 8),
          GgButton('Cerrar sesión', ghost: true, expand: true, icon: Icons.logout, onTap: _cerrarSesion),
        ]),
      ),
      if (!kIsWeb)
        GgCard(
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            const SecTitle('Seguridad'),
            SwitchListTile(
              contentPadding: EdgeInsets.zero,
              value: Desbloqueo.activo(st.store),
              onChanged: _cambiandoBloqueo ? null : (v) => _cambiarBloqueo(st, v),
              title: const Text('Pedir huella o bloqueo del teléfono'),
              subtitle: Text('Al abrir DIRECTA y al volver después de ${Desbloqueo.minutosEnSegundoPlano} minutos. '
                  'Si no funciona, puedes entrar con tu correo y contraseña.',
                  style: TextStyle(fontSize: Fs.sm, color: c.text2)),
            ),
          ]),
        ),
      GgCard(
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          const SecTitle('Apariencia'),
          SwitchListTile(
            contentPadding: EdgeInsets.zero,
            value: st.themeMode == ThemeMode.dark,
            onChanged: (_) => st.toggleTheme(),
            title: const Text('Tema oscuro'),
          ),
          Text('Tamaño de letra: ${(st.textScale * 100).round()}%', style: TextStyle(color: c.text2)),
          Slider(value: st.textScale, min: 0.8, max: 1.4, divisions: 6, activeColor: Brand.accent, onChanged: st.setTextScale),
        ]),
      ),
    ]);
  }
}
