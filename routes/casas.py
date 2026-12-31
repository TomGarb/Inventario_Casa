from flask import Blueprint, render_template, request, jsonify, session, redirect, url_for, flash
from flask_login import login_required, current_user
from models.database import db, Casa, UsuarioCasa, Usuario
from utils import generar_codigo_casa, crear_solicitud_union

casas_bp = Blueprint('casas', __name__)


def _render_casas_view():
    mis_casas = UsuarioCasa.query.filter_by(
        usuario_id=current_user.id,
        estado_invitacion='aceptada'
    ).all()

    # Backfill automático de código de invitación para casas antiguas sin código
    modificado = False
    for rel in mis_casas:
        if rel.rol == 'admin' and rel.casa and not rel.casa.codigo_invitacion:
            rel.casa.codigo_invitacion = generar_codigo_casa()
            modificado = True
    if modificado:
        db.session.commit()

    mis_solicitudes = UsuarioCasa.query.filter_by(
        usuario_id=current_user.id,
        estado_invitacion='pendiente'
    ).all()

    admin_casa_ids = [r.casa_id for r in mis_casas if r.rol == 'admin']
    solicitudes_recibidas = []
    if admin_casa_ids:
        solicitudes_recibidas = UsuarioCasa.query.filter(
            UsuarioCasa.casa_id.in_(admin_casa_ids),
            UsuarioCasa.estado_invitacion == 'pendiente'
        ).all()

    return render_template(
        'views/casas.html',
        active_page='casas',
        mis_casas=mis_casas,
        mis_solicitudes=mis_solicitudes,
        solicitudes_recibidas=solicitudes_recibidas,
        current_casa_id=session.get('current_casa_id')
    )


@casas_bp.route('/casas')
@login_required
def gestionar_casas():
    return _render_casas_view()


@casas_bp.route('/casas/seleccionar', methods=['GET', 'POST'])
@login_required
def seleccionar():
    if request.method == 'POST':
        data = request.get_json() or {}
        casa_id = data.get('casa_id')
        if casa_id:
            relacion = UsuarioCasa.query.filter_by(
                usuario_id=current_user.id,
                casa_id=casa_id,
                estado_invitacion='aceptada'
            ).first()
            if relacion:
                session['current_casa_id'] = casa_id
                current_user.casa_activa_id = casa_id
                db.session.commit()
                return jsonify({'success': True})
            return jsonify({'error': 'No perteneces a esta casa'}), 403
        return jsonify({'error': 'Falta casa_id'}), 400

    return _render_casas_view()


@casas_bp.route('/casas/nueva', methods=['GET', 'POST'])
@login_required
def nueva():
    if request.method == 'POST':
        data = request.get_json() or {}
        nombre = (data.get('nombre') or '').strip()
        if nombre:
            nueva_casa = Casa(
                nombre=nombre,
                codigo_invitacion=generar_codigo_casa(),
                password_hash=None
            )
            db.session.add(nueva_casa)
            db.session.flush()

            rel = UsuarioCasa(
                usuario_id=current_user.id,
                casa_id=nueva_casa.id,
                rol='admin',
                estado_invitacion='aceptada'
            )
            db.session.add(rel)

            current_user.casa_activa_id = nueva_casa.id
            session['current_casa_id'] = nueva_casa.id
            db.session.commit()
            return jsonify({'success': True, 'casa_id': nueva_casa.id})
        return jsonify({'error': 'Nombre requerido'}), 400

    return render_template(
        'views/casas.html',
        active_page='casas',
        mis_casas=[],
        mis_solicitudes=[],
        solicitudes_recibidas=[],
        current_casa_id=None,
        mostrar_nueva=True
    )


@casas_bp.route('/unirse/<codigo>', methods=['GET'])
def unirse_por_link(codigo):
    codigo_limpio = (codigo or '').strip().upper()
    casa = Casa.query.filter_by(codigo_invitacion=codigo_limpio).first()
    if not casa:
        flash('El link de acceso no es válido o la casa ya no existe.', 'danger')
        if current_user.is_authenticated:
            return redirect(url_for('casas.gestionar_casas'))
        return redirect(url_for('auth.login_page'))

    if not current_user.is_authenticated:
        session['pending_join_code'] = casa.codigo_invitacion
        return redirect(url_for('auth.register_page'))

    estado, msg = crear_solicitud_union(current_user, casa)
    if estado == 'ya_miembro':
        session['current_casa_id'] = casa.id
        current_user.casa_activa_id = casa.id
        db.session.commit()
        flash(msg, 'info')
        return redirect(url_for('main.dashboard'))

    flash(msg, 'info' if estado == 'ya_pendiente' else 'success')
    return redirect(url_for('casas.gestionar_casas'))


@casas_bp.route('/api/casas/buscar', methods=['GET'])
@login_required
def buscar_casas():
    q = (request.args.get('q') or '').strip()
    if len(q) < 3:
        return jsonify([])

    mis_ids = [r.casa_id for r in UsuarioCasa.query.filter_by(usuario_id=current_user.id).all()]
    query = Casa.query.filter(Casa.nombre.ilike(f'%{q}%'))
    if mis_ids:
        query = query.filter(~Casa.id.in_(mis_ids))

    casas = query.order_by(Casa.nombre.asc()).limit(10).all()
    resultados = []
    for c in casas:
        admin_rel = UsuarioCasa.query.filter_by(
            casa_id=c.id,
            rol='admin',
            estado_invitacion='aceptada'
        ).first()
        resultados.append({
            'id': c.id,
            'nombre': c.nombre,
            'admin': admin_rel.usuario.username if (admin_rel and admin_rel.usuario) else 'Desconocido'
        })
    return jsonify(resultados)


@casas_bp.route('/api/casas/solicitar', methods=['POST'])
@login_required
def solicitar_union():
    data = request.get_json() or {}
    casa_id = data.get('casa_id')
    if not casa_id:
        return jsonify({'error': 'Falta casa_id'}), 400

    casa = db.session.get(Casa, casa_id)
    if not casa:
        return jsonify({'error': 'Casa no encontrada'}), 404

    estado, msg = crear_solicitud_union(current_user, casa)
    if estado == 'creada':
        return jsonify({'success': True, 'mensaje': msg}), 201
    return jsonify({'error': msg}), 400


@casas_bp.route('/api/casas/solicitudes/responder', methods=['POST'])
@login_required
def responder_solicitud():
    data = request.get_json() or {}
    casa_id = data.get('casa_id')
    usuario_id = data.get('usuario_id')
    accion = data.get('accion')

    if not casa_id or not usuario_id or accion not in ('aceptar', 'rechazar'):
        return jsonify({'error': 'Parámetros inválidos'}), 400

    rel_admin = UsuarioCasa.query.filter_by(
        usuario_id=current_user.id,
        casa_id=casa_id,
        rol='admin',
        estado_invitacion='aceptada'
    ).first()
    if not rel_admin:
        return jsonify({'error': 'Solo administradores de la casa pueden gestionar solicitudes'}), 403

    solicitud = UsuarioCasa.query.filter_by(
        usuario_id=usuario_id,
        casa_id=casa_id,
        estado_invitacion='pendiente'
    ).first()
    if not solicitud:
        return jsonify({'error': 'Solicitud no encontrada'}), 404

    username = solicitud.usuario.username if solicitud.usuario else 'Usuario'
    if accion == 'aceptar':
        solicitud.estado_invitacion = 'aceptada'
        if solicitud.usuario and solicitud.usuario.casa_activa_id is None:
            solicitud.usuario.casa_activa_id = casa_id
        db.session.commit()
        return jsonify({'success': True, 'mensaje': f'Solicitud de {username} aceptada.'})

    db.session.delete(solicitud)
    db.session.commit()
    return jsonify({'success': True, 'mensaje': f'Solicitud de {username} rechazada.'})


@casas_bp.route('/api/casas/solicitudes/cancelar', methods=['POST'])
@login_required
def cancelar_solicitud():
    data = request.get_json() or {}
    casa_id = data.get('casa_id')
    if not casa_id:
        return jsonify({'error': 'Falta casa_id'}), 400

    solicitud = UsuarioCasa.query.filter_by(
        usuario_id=current_user.id,
        casa_id=casa_id,
        estado_invitacion='pendiente'
    ).first()
    if not solicitud:
        return jsonify({'error': 'Solicitud no encontrada'}), 404

    db.session.delete(solicitud)
    db.session.commit()
    return jsonify({'success': True, 'mensaje': 'Solicitud cancelada.'})


@casas_bp.route('/casas/<int:casa_id>/edit', methods=['POST'])
@login_required
def editar_casa(casa_id):
    data = request.get_json() or {}
    nombre = (data.get('nombre') or '').strip()

    relacion = UsuarioCasa.query.filter_by(
        usuario_id=current_user.id,
        casa_id=casa_id,
        rol='admin',
        estado_invitacion='aceptada'
    ).first()
    if not relacion:
        return jsonify({'error': 'No tienes permisos de administrador en esta casa'}), 403

    casa = Casa.query.get_or_404(casa_id)
    if nombre:
        casa.nombre = nombre
        db.session.commit()
        return jsonify({'success': True})
    return jsonify({'error': 'Nombre inválido'}), 400


@casas_bp.route('/casas/<int:casa_id>/delete', methods=['POST'])
@login_required
def eliminar_casa(casa_id):
    relacion = UsuarioCasa.query.filter_by(
        usuario_id=current_user.id,
        casa_id=casa_id,
        rol='admin',
        estado_invitacion='aceptada'
    ).first()
    if not relacion:
        return jsonify({'error': 'No tienes permisos de administrador en esta casa'}), 403

    casa = Casa.query.get_or_404(casa_id)

    from models.database import (IngredienteReceta, Receta, MenuSemanal,
                                 HistorialTarea, SaltoTarea, Tarea, ModeloTarea, Movimiento, Producto, SubUbicacion,
                                 Ubicacion, Sala, Comercio, EventoLogistico, HorarioComidas,
                                 SuscripcionDeporte, Mascota, ConfiguracionGlobal)

    # 1. Leaves to Roots (Order matters for foreign keys if no ON DELETE CASCADE in DB)
    IngredienteReceta.query.filter_by(casa_id=casa.id).delete()
    Receta.query.filter_by(casa_id=casa.id).delete()
    MenuSemanal.query.filter_by(casa_id=casa.id).delete()

    HistorialTarea.query.filter_by(casa_id=casa.id).delete()
    SaltoTarea.query.filter_by(casa_id=casa.id).delete()
    Tarea.query.filter_by(casa_id=casa.id).delete()
    ModeloTarea.query.filter_by(casa_id=casa.id).delete()

    Movimiento.query.filter_by(casa_id=casa.id).delete()
    Producto.query.filter_by(casa_id=casa.id).delete()

    SubUbicacion.query.filter_by(casa_id=casa.id).delete()
    Ubicacion.query.filter_by(casa_id=casa.id).delete()

    Sala.query.filter_by(casa_id=casa.id).delete()
    Comercio.query.filter_by(casa_id=casa.id).delete()

    EventoLogistico.query.filter_by(casa_id=casa.id).delete()
    HorarioComidas.query.filter_by(casa_id=casa.id).delete()
    SuscripcionDeporte.query.filter_by(casa_id=casa.id).delete()
    Mascota.query.filter_by(casa_id=casa.id).delete()

    ConfiguracionGlobal.query.filter_by(casa_id=casa.id).delete()
    UsuarioCasa.query.filter_by(casa_id=casa.id).delete()

    # Update users who had this house as active
    usuarios_afectados = Usuario.query.filter_by(casa_activa_id=casa.id).all()
    for u in usuarios_afectados:
        otra_casa = UsuarioCasa.query.filter_by(usuario_id=u.id, estado_invitacion='aceptada').first()
        u.casa_activa_id = otra_casa.casa_id if otra_casa else None
        if current_user.id == u.id:
            session['current_casa_id'] = u.casa_activa_id

    db.session.delete(casa)
    db.session.commit()

    return jsonify({'success': True})
