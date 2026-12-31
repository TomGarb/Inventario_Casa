from functools import wraps
import re
import logging
from collections import defaultdict
from datetime import datetime, date, timedelta
import pytz
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton
from models.database import Usuario, UsuarioCasa, Producto, Ubicacion, Comercio, Movimiento, Tarea, EventoLogistico, Receta, MenuSemanal
from extensions import db, bot
from utils import is_authorized

_bot_app = None
TZ_AR = pytz.timezone('America/Argentina/Buenos_Aires')

def get_app():
    global _bot_app
    if _bot_app:
        return _bot_app
    try:
        from app import app
        return app
    except ImportError:
        return None

def with_app_context(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        from app import bot_tenant_var
        with get_app().app_context():
            chat_id = None
            if args and hasattr(args[0], 'chat'):
                chat_id = args[0].chat.id
            elif args and hasattr(args[0], 'message'):
                chat_id = args[0].message.chat.id
            
            if chat_id:
                u = Usuario.query.filter_by(telegram_chat_id=str(chat_id)).first()
                if u and u.casa_activa_id:
                    bot_tenant_var.set(str(u.casa_activa_id))
                    
            return func(*args, **kwargs)
    return wrapper


def _get_usuarios_casa(telegram_user_id):
    """Devuelve los usuarios pertenecientes a la casa activa del usuario de Telegram."""
    user = Usuario.query.filter_by(telegram_chat_id=str(telegram_user_id)).first()
    if user and user.casa_activa_id:
        rels = UsuarioCasa.query.filter_by(casa_id=user.casa_activa_id, estado_invitacion='aceptada').all()
        return [r.usuario for r in rels if r.usuario]
    return Usuario.query.filter_by(is_tablet=False).all()


def safe_telegram_send(chat_id, mensaje, reply_markup=None, parse_mode='HTML'):
    if not bot:
        return False
    if parse_mode == 'Markdown':
        mensaje = mensaje.replace('**', '*')
    try:
        bot.send_message(chat_id, mensaje, reply_markup=reply_markup, parse_mode=parse_mode)
        return True
    except Exception as e:
        err_str = str(e).lower()
        if "can't parse entities" in err_str and parse_mode:
            logging.warning(f"Falló el parseo {parse_mode}, enviando como texto plano: {e}")
            try:
                bot.send_message(chat_id, mensaje, reply_markup=reply_markup, parse_mode=None)
                return True
            except Exception as e2:
                logging.error(f"Error enviando mensaje plano a {chat_id}: {e2}")
                return False
        logging.error(f"Error enviando mensaje a {chat_id}: {e}")
        return False

def safe_telegram_reply(message, texto, reply_markup=None, parse_mode='HTML'):
    if not bot:
        return False
    if parse_mode == 'Markdown':
        texto = texto.replace('**', '*')
    try:
        bot.reply_to(message, texto, reply_markup=reply_markup, parse_mode=parse_mode)
        return True
    except Exception as e:
        err_str = str(e).lower()
        if "can't parse entities" in err_str and parse_mode:
            logging.warning(f"Falló el parseo {parse_mode}, enviando como texto plano: {e}")
            try:
                bot.reply_to(message, texto, reply_markup=reply_markup, parse_mode=None)
                return True
            except Exception as e2:
                logging.error(f"Error enviando mensaje plano de respuesta: {e2}")
                return False
        logging.error(f"Error respondiendo mensaje: {e}")
        return False

def enviar_al_grupo(mensaje, reply_markup=None, parse_mode='HTML'):
    from app import ADMIN_CHAT_ID
    from models.database import ConfiguracionGlobal
    with get_app().app_context():
        config = ConfiguracionGlobal.query.first()
        grupo_id = config.grupo_principal_telegram_id if config and config.grupo_principal_telegram_id else ADMIN_CHAT_ID
        if grupo_id:
            return safe_telegram_send(grupo_id, mensaje, reply_markup=reply_markup, parse_mode=parse_mode)
    return False

def enviar_al_usuario(usuario_id, mensaje, reply_markup=None, parse_mode='HTML'):
    with get_app().app_context():
        usuario = db.session.get(Usuario, usuario_id)
        if usuario and usuario.telegram_chat_id:
            return safe_telegram_send(usuario.telegram_chat_id, mensaje, reply_markup=reply_markup, parse_mode=parse_mode)
    return False

def enviar_listas_agrupadas(chat_id, comercio_objetivo=None):
    app_ctx = get_app()
    if not app_ctx:
        return
    with app_ctx.app_context():
        if comercio_objetivo:
            if comercio_objetivo == "Sin Comercio":
                productos_en_lista = Producto.query.filter_by(en_lista=True, comercio_id=None).all()
            else:
                comercio = Comercio.query.filter_by(nombre=comercio_objetivo).first()
                if comercio:
                    productos_en_lista = Producto.query.filter_by(en_lista=True, comercio_id=comercio.id).all()
                else:
                    safe_telegram_send(chat_id, f"❌ No se encontró el comercio '{comercio_objetivo}'.")
                    return
        else:
            productos_en_lista = Producto.query.filter_by(en_lista=True).all()
            
        if not productos_en_lista:
            safe_telegram_send(chat_id, "🛒 Tu lista de compras está vacía.")
            return

        grupos = defaultdict(list)
        for p in productos_en_lista:
            nombre_comercio = p.rel_comercio.nombre if p.rel_comercio else "Sin Comercio"
            grupos[nombre_comercio].append(p)
            
        for comercio, productos in grupos.items():
            markup = telebot.types.InlineKeyboardMarkup()
            for p in productos:
                boton = telebot.types.InlineKeyboardButton(
                    text=f"⬜ {p.nombre} (Stock: {p.stock_actual})", 
                    callback_data=f"comprar_{p.id}"
                )
                markup.add(boton)
            safe_telegram_send(chat_id, f"📍 **{comercio}:**", reply_markup=markup, parse_mode='Markdown')


def enviar_sugerencias_compra(chat_id):
    sugerencias = Producto.query.filter(
        Producto.es_temporal == False,
        Producto.stock_actual <= Producto.stock_minimo,
        Producto.en_lista == False
    ).all()
    if not sugerencias:
        safe_telegram_send(chat_id, "✅ Todo en orden, no hay productos faltantes fuera de la lista.")
        return
        
    grupos = defaultdict(list)
    for p in sugerencias:
        comercio = p.rel_comercio.nombre if p.rel_comercio else "Sin Comercio"
        grupos[comercio].append(p)
        
    for comercio, productos in grupos.items():
        mensaje = f"Tienes {len(productos)} productos en **{comercio}** con stock bajo. ¿Deseas agregarlos a la lista?\n\n"
        for p in productos:
            mensaje += f"- {p.nombre} (Stock: {p.stock_actual}/{p.stock_minimo})\n"
        
        ids_str = ",".join([str(p.id) for p in productos][:10])
        markup = InlineKeyboardMarkup()
        markup.add(
            InlineKeyboardButton(text="✅ Agregar a la lista", callback_data=f"sugerir_add_{comercio}_{ids_str}"),
            InlineKeyboardButton(text="❌ Ignorar", callback_data="sugerir_ignorar")
        )
        safe_telegram_send(chat_id, mensaje, reply_markup=markup, parse_mode='Markdown')


pending_menu_config = {}


def guardar_menu_desde_bot(chat_id, dia_semana, tipo_comida, nombre):
    try:
        with get_app().app_context():
            receta = Receta.query.filter(Receta.nombre.ilike(f"%{nombre}%")).first()
            if not receta:
                receta = Receta(nombre=nombre, tipo=tipo_comida, es_rapida=True)
                db.session.add(receta)
                db.session.flush()

            dias_es = {
                'Lunes': 0, 'Martes': 1, 'Miércoles': 2, 'Jueves': 3, 'Viernes': 4, 'Sábado': 5, 'Domingo': 6,
                'LUNES': 0, 'MARTES': 1, 'MIÉRCOLES': 2, 'MIERCOLES': 2, 'JUEVES': 3, 'VIERNES': 4, 'SÁBADO': 5, 'SABADO': 5, 'DOMINGO': 6
            }
            dia_clean = dia_semana.capitalize()
            if dia_clean == 'Miercoles':
                dia_clean = 'Miércoles'
            if dia_clean == 'Sabado':
                dia_clean = 'Sábado'

            hoy = datetime.now(TZ_AR).date()
            dia_actual_idx = hoy.weekday()
            target_idx = dias_es.get(dia_clean, 0)
            delta = target_idx - dia_actual_idx
            fecha_asignada = hoy + timedelta(days=delta)

            existente = MenuSemanal.query.filter_by(
                dia_semana=dia_clean,
                tipo_comida=tipo_comida,
                fecha_asignada=fecha_asignada
            ).first()

            if existente:
                db.session.delete(existente)
                db.session.flush()

            nuevo_menu = MenuSemanal(
                dia_semana=dia_clean,
                tipo_comida=tipo_comida,
                receta_id=receta.id,
                fecha_asignada=fecha_asignada
            )
            db.session.add(nuevo_menu)
            db.session.commit()
            safe_telegram_send(chat_id, f"✅ ¡Listo! Guardé **{nombre}** para el **{tipo_comida}** del **{dia_clean}**.", parse_mode="Markdown")
    except Exception as e:
        logging.error(f"[Menú Bot] Error al guardar menú: {e}", exc_info=True)
        safe_telegram_send(chat_id, f"❌ Error al guardar en el menú: {e}")

def procesar_menu_config(chat_id):
    markup = InlineKeyboardMarkup(row_width=2)
    dias = [
        ("Lunes", "menu_dia_lunes"),
        ("Martes", "menu_dia_martes"),
        ("Miércoles", "menu_dia_miercoles"),
        ("Jueves", "menu_dia_jueves"),
        ("Viernes", "menu_dia_viernes"),
        ("Sábado", "menu_dia_sabado"),
        ("Domingo", "menu_dia_domingo")
    ]
    botones = [InlineKeyboardButton(nombre, callback_data=cb) for nombre, cb in dias]
    markup.add(*botones)
    markup.add(InlineKeyboardButton("❌ Cancelar", callback_data="cancel_menu"))
    safe_telegram_send(chat_id, "✏️ Selecciona el día que deseas cargar o modificar:", reply_markup=markup)


def registrar_handlers(bot, app):
    global _bot_app
    _bot_app = app

    # 1. COMANDOS
    @bot.message_handler(commands=['desvincular'])
    @with_app_context
    def cmd_desvincular(message):
        try:
            user = Usuario.query.filter_by(telegram_chat_id=str(message.chat.id)).first()
            if user:
                user.telegram_chat_id = None
                db.session.commit()
                safe_telegram_send(message.chat.id, "✅ Tu cuenta ha sido desvinculada de este dispositivo. Puedes usar /vincular desde otro número para reconectar.")
            else:
                safe_telegram_send(message.chat.id, "❌ No hay ninguna cuenta vinculada a este chat.")
        except Exception as e:
            logging.error(f"Error en /desvincular: {e}")

    @bot.message_handler(commands=['ayuda', 'comandos'])
    @with_app_context
    def cmd_ayuda(message):
        texto = '''🤖 *Comandos de HomeStock*:
• /start - Inicia el bot y muestra el menú principal.
• /vincular <código> - Conecta tu cuenta de HomeStock.
• /desvincular - Desconecta este chat de tu cuenta.
• /menu - Despliega los botones de cada módulo (con opciones de consulta y carga/edición).
• /compras - Muestra la lista de compras pendiente.
• /comprado <producto> [cantidad] - Marca un producto comprado y suma stock.
• /añadir <nombre> <stock> [ubicación] - Crea un producto rápidamente.
• /sugerir_compra - Lista productos por debajo del stock mínimo.
• /cancelar - Cancela la operación actual.
• /ping - Verifica si el bot está en línea.'''
        safe_telegram_send(message.chat.id, texto, parse_mode="Markdown")

    @bot.message_handler(commands=['compras'])
    @with_app_context
    def cmd_compras(message):
        if not is_authorized(message.from_user.id):
            return
        enviar_listas_agrupadas(message.chat.id)

    @bot.message_handler(commands=['ping'])
    @with_app_context
    def test_ping(message):
        bot.reply_to(message, "¡Pong! El bot está vivo y escuchando.")

    @bot.message_handler(commands=['menus', 'menu'])
    @with_app_context
    def handle_menus_command(message):
        try:
            if not is_authorized(message.from_user.id):
                return
            bot.clear_step_handler_by_chat_id(message.chat.id)
            enviar_menu_principal(message.chat.id)
        except Exception as e:
            logging.error(f"Error en handler de menú: {e}")
            bot.reply_to(message, "Hubo un error interno. Revisa la consola.")

    @bot.message_handler(commands=['start'])
    @with_app_context
    def cmd_start(message):
        if is_authorized(message.from_user.id):
            bot.clear_step_handler_by_chat_id(message.chat.id)
            safe_telegram_reply(message, "¡Hola de nuevo! Aquí tienes el menú principal:")
            enviar_menu_principal(message.chat.id)
        else:
            safe_telegram_reply(message, "¡Hola! Bienvenido a HomeStock. Para vincular tu cuenta, ingresa a la aplicación web, ve a tu Perfil, genera un token y envíalo aquí con el comando:\n/vincular <Tu Token>")

    @bot.message_handler(commands=['vincular'])
    @with_app_context
    def cmd_vincular(message):
        from sqlalchemy.exc import IntegrityError
        try:
            partes = message.text.split(maxsplit=1)
            if len(partes) < 2:
                safe_telegram_send(message.chat.id, "⚠️ Formato incorrecto. Debes usar: /vincular TU_CODIGO")
                return
                
            codigo_ingresado = partes[1].strip()
            try:
                usuario = db.session.query(Usuario).filter_by(telegram_link_token=codigo_ingresado).first()
                if not usuario:
                    safe_telegram_send(message.chat.id, "❌ Código de vinculación inválido o no existe.")
                    return
                    
                if usuario.telegram_chat_id and str(usuario.telegram_chat_id).strip() != "":
                    if str(usuario.telegram_chat_id) == str(message.chat.id):
                        safe_telegram_send(message.chat.id, "✅ Este dispositivo ya está vinculado a esta cuenta.")
                    else:
                        safe_telegram_send(message.chat.id, "⚠️ Este código ya está en uso por otro dispositivo. Desvincúlalo primero.")
                    return

                old_user = db.session.query(Usuario).filter_by(telegram_chat_id=str(message.chat.id)).first()
                if old_user and old_user.id != usuario.id:
                    old_user.telegram_chat_id = None

                usuario.telegram_chat_id = str(message.chat.id)
                usuario.telegram_link_token = None
                db.session.commit()
                
                rol_str = "(Admin)" if usuario.is_admin else ""
                safe_telegram_send(message.chat.id, f"✅ ¡Vinculación exitosa! Bienvenido/a, {usuario.username} {rol_str}.")
                enviar_menu_principal(message.chat.id)
            except IntegrityError as e:
                db.session.rollback()
                logging.error(f"Error de integridad en /vincular: {e}")
                safe_telegram_send(message.chat.id, "Error en la base de datos (Unique Constraint). Revisa la consola.")
            except Exception as e:
                db.session.rollback()
                logging.error(f"Error general en /vincular: {e}")
                safe_telegram_send(message.chat.id, "Ocurrió un error interno.")
        except Exception as e:
            logging.error(f"Error fuera de contexto en /vincular: {e}")
            safe_telegram_send(message.chat.id, "❌ Ocurrió un error general.")

    @bot.message_handler(commands=['comprado'])
    @with_app_context
    def handle_comprado(message):
        if not is_authorized(message.from_user.id):
            return
        texto = message.text.replace('/comprado', '').strip()
        if not texto:
            safe_telegram_reply(message, "⚠️ Usa: /comprado <producto> [cantidad]")
            return
            
        partes = texto.split()
        cantidad = 1
        nombre_producto = texto
        
        if partes[-1].isdigit():
            cantidad = int(partes[-1])
            nombre_producto = " ".join(partes[:-1])

        producto = Producto.query.filter(Producto.nombre.ilike(f"%{nombre_producto}%")).first()
        if not producto:
            safe_telegram_reply(message, f"❌ No encontré '{nombre_producto}' en la base de datos.")
            return
            
        producto.stock_actual += cantidad
        producto.en_lista = False
        db.session.commit()
        safe_telegram_reply(message, f"✅ '{producto.nombre}' actualizado. Nuevo stock: {producto.stock_actual}")

    @bot.message_handler(commands=['test_lista'])
    @with_app_context
    def cmd_test_lista(message):
        if not is_authorized(message.from_user.id):
            return
        enviar_listas_agrupadas(message.chat.id)

    @bot.message_handler(commands=['sugerir_compra'])
    @with_app_context
    def sugerir_compra(message):
        if not is_authorized(message.from_user.id):
            return
        enviar_sugerencias_compra(message.chat.id)

    @bot.message_handler(commands=['añadir', 'add'])
    @with_app_context
    def cmd_anadir(message):
        if not is_authorized(message.from_user.id):
            return
        texto = message.text.replace('/añadir', '').replace('/add', '').strip()
        if not texto:
            safe_telegram_reply(message, "Uso: /añadir <nombre> <stock> <ubicacion>")
            return
            
        partes = texto.split()
        stock = None
        stock_idx = -1
        
        for i, part in enumerate(partes):
            try:
                stock = float(part)
                stock_idx = i
                break
            except ValueError:
                pass
                
        if stock_idx == -1 or stock_idx == 0:
            safe_telegram_reply(message, "No se pudo interpretar el formato. Asegúrate de incluir el stock.\nEjemplo: /añadir Leche 2 Heladera")
            return
            
        nombre = " ".join(partes[:stock_idx]).strip()
        ubicacion_nombre = " ".join(partes[stock_idx+1:]).strip()
        
        ubi_id = None
        ubi = None
        if ubicacion_nombre:
            ubi = Ubicacion.query.filter(Ubicacion.nombre.ilike(f"%{ubicacion_nombre}%")).first()
            if ubi:
                ubi_id = ubi.id
            else:
                safe_telegram_reply(message, f"⚠️ No se encontró la ubicación '{ubicacion_nombre}'. El producto quedará Sin Asignar.")
                
        nuevo_prod = Producto(
            nombre=nombre.capitalize(),
            stock_actual=stock,
            stock_minimo=1.0,
            ubicacion_id=ubi_id,
            unidad_medida='unidades'
        )
        db.session.add(nuevo_prod)
        db.session.flush()
        
        mov = Movimiento(
            descripcion="Añadido vía Telegram",
            producto_id=nuevo_prod.id,
            tipo="add",
            cantidad=stock
        )
        db.session.add(mov)
        db.session.commit()
        
        msg = f"✅ Producto '{nuevo_prod.nombre}' creado con éxito con {stock} unidades."
        if ubi_id and ubi:
            msg += f" (Ubicado en {ubi.nombre})"
        safe_telegram_reply(message, msg)

    @bot.message_handler(commands=['cancelar'])
    @with_app_context
    def cmd_cancelar(message):
        pending_menu_config.pop(message.chat.id, None)
        bot.clear_step_handler_by_chat_id(message.chat.id)
        bot.reply_to(message, '🛑 Operación cancelada. Puedes continuar con normalidad.')

    # 2. CALLBACKS DE SUBMENÚS POR MÓDULO (CONSULTA / MODIFICACIÓN)
    @bot.callback_query_handler(func=lambda call: call.data.startswith('mod_'))
    @with_app_context
    def handle_module_action(call):
        if not is_authorized(call.from_user.id):
            return
        bot.answer_callback_query(call.id)
        chat_id = call.message.chat.id
        action = call.data

        # --- INVENTARIO ---
        if action == 'mod_inv_bajo':
            bajos = Producto.query.filter(
                Producto.es_temporal == False,
                Producto.stock_actual <= Producto.stock_minimo
            ).order_by(Producto.nombre.asc()).all()
            if not bajos:
                safe_telegram_send(chat_id, "✅ Todo el inventario está por encima del stock mínimo.")
                return
            lineas = ["⚠️ <b>Productos en stock crítico:</b>\n"]
            for p in bajos:
                en_lista_txt = " 🛒" if p.en_lista else ""
                lineas.append(f"• <b>{p.nombre}</b>: {p.stock_actual}/{p.stock_minimo} {p.unidad_medida}{en_lista_txt}")
            safe_telegram_send(chat_id, "\n".join(lineas), parse_mode='HTML')
            return

        if action == 'mod_inv_buscar':
            msg = bot.send_message(chat_id, "🔍 Escribe el nombre (o parte del nombre) del producto que quieres consultar:")
            bot.register_next_step_handler(msg, procesar_consulta_inventario)
            return

        if action == 'mod_inv_modificar':
            msg = bot.send_message(
                chat_id,
                "✏️ <b>Alta / Baja / Modificar Stock</b>\n\nEnvíame los datos con este formato:\n<code>Acción - Producto - Cantidad</code>\n\n<i>Acciones permitidas: Alta, Baja, Modificar</i>\n<i>Ejemplo: Baja - Leche - 1</i>",
                parse_mode='HTML'
            )
            bot.register_next_step_handler(msg, procesar_estado_inventario)
            return

        # --- COMPRAS ---
        if action == 'mod_comp_ver':
            enviar_listas_agrupadas(chat_id)
            return

        if action == 'mod_comp_agregar':
            msg = bot.send_message(
                chat_id,
                "➕ Escribe los productos para agregar a la lista de compras (uno por línea o separados por coma):"
            )
            bot.register_next_step_handler(msg, procesar_agregar_compras)
            return

        if action == 'mod_comp_sugerir':
            enviar_sugerencias_compra(chat_id)
            return

        # --- TAREAS ---
        if action == 'mod_tar_ver':
            pendientes = Tarea.query.filter_by(completada=False).order_by(Tarea.fecha_programada.asc()).limit(15).all()
            if not pendientes:
                safe_telegram_send(chat_id, "✨ ¡No hay tareas pendientes!")
                return
            markup = InlineKeyboardMarkup()
            lineas = ["📋 <b>Tareas Pendientes</b> (toca una para marcarla completada):\n"]
            for t in pendientes:
                fecha_txt = t.fecha_programada.strftime('%d/%m') if t.fecha_programada else 'Sin fecha'
                asignados = ", ".join(u.username for u in t.usuarios) if t.usuarios else "Sin asignar"
                lineas.append(f"• <b>{t.nombre}</b> ({fecha_txt}) — {asignados}")
                markup.add(InlineKeyboardButton(f"✅ Completar: {t.nombre} ({fecha_txt})", callback_data=f"done_tarea_{t.id}"))
            safe_telegram_send(chat_id, "\n".join(lineas), reply_markup=markup, parse_mode='HTML')
            return

        if action == 'mod_tar_crear':
            msg = bot.send_message(
                chat_id,
                "➕ <b>Crear Tarea</b>\n\nEnvíame los datos con este formato:\n<code>Tarea - Prioridad - Vencimiento (DD/MM) - Asignado_a</code>\n\n<i>Prioridades: Alta, Media, Baja</i>\n<i>Asignado_a: 'Todos', o nombres como 'Juan, Ana'</i>",
                parse_mode='HTML'
            )
            bot.register_next_step_handler(msg, procesar_estado_tareas)
            return

        # --- LOGÍSTICA ---
        if action == 'mod_log_ver':
            user = Usuario.query.filter_by(telegram_chat_id=str(call.from_user.id)).first()
            ahora = datetime.now(TZ_AR).replace(tzinfo=None)
            query = EventoLogistico.query.filter(EventoLogistico.fecha_inicio >= ahora)
            if user and user.casa_activa_id:
                query = query.filter(EventoLogistico.casa_id == user.casa_activa_id)
            eventos = query.order_by(EventoLogistico.fecha_inicio.asc()).limit(10).all()
            if not eventos:
                safe_telegram_send(chat_id, "📅 No hay próximos eventos programados.")
                return
            lineas = ["📅 <b>Próximos Eventos Logísticos:</b>\n"]
            for ev in eventos:
                fecha_txt = ev.fecha_inicio.strftime('%d/%m %H:%M')
                asignado = f" ({ev.asignado.username})" if ev.asignado else ""
                lineas.append(f"• <b>{fecha_txt}hs</b> — {ev.titulo}{asignado}")
            safe_telegram_send(chat_id, "\n".join(lineas), parse_mode='HTML')
            return

        if action == 'mod_log_crear':
            msg = bot.send_message(
                chat_id,
                "➕ <b>Agendar Evento</b>\n\nEnvíame los datos con este formato:\n<code>Título - Fecha (DD/MM) - Hora (HH:MM) - Asignado_a</code>\n\n<i>Asignado_a: 'Todos', o nombres como 'Juan, Ana'</i>",
                parse_mode='HTML'
            )
            bot.register_next_step_handler(msg, procesar_estado_logistica)
            return

        if action == 'mod_log_borrar':
            user = Usuario.query.filter_by(telegram_chat_id=str(call.from_user.id)).first()
            ahora = datetime.now(TZ_AR).replace(tzinfo=None)
            query = EventoLogistico.query.filter(EventoLogistico.fecha_inicio >= ahora)
            if user and user.casa_activa_id:
                query = query.filter(EventoLogistico.casa_id == user.casa_activa_id)
            eventos = query.order_by(EventoLogistico.fecha_inicio.asc()).limit(8).all()
            if not eventos:
                safe_telegram_send(chat_id, "📅 No hay eventos futuros para eliminar.")
                return
            markup = InlineKeyboardMarkup()
            for ev in eventos:
                fecha_txt = ev.fecha_inicio.strftime('%d/%m %H:%M')
                markup.add(InlineKeyboardButton(f"🗑️ {fecha_txt} - {ev.titulo[:30]}", callback_data=f"del_evento_{ev.id}"))
            safe_telegram_send(chat_id, "Selecciona el evento que deseas eliminar:", reply_markup=markup)
            return

        # --- COMIDAS (MENÚS) ---
        if action == 'mod_menu_hoy':
            hoy = datetime.now(TZ_AR).date()
            menus_hoy = MenuSemanal.query.filter_by(fecha_asignada=hoy).all()
            if not menus_hoy:
                safe_telegram_send(chat_id, "🍽️ No hay comidas cargadas para hoy.")
                return
            orden = {'Desayuno': 1, 'Almuerzo': 2, 'Merienda': 3, 'Cena': 4}
            menus_hoy.sort(key=lambda m: orden.get(m.tipo_comida, 9))
            lineas = [f"🍽️ <b>Menú de Hoy ({hoy.strftime('%d/%m')}):</b>\n"]
            for m in menus_hoy:
                lineas.append(f"• <b>{m.tipo_comida}:</b> {m.receta.nombre}")
            safe_telegram_send(chat_id, "\n".join(lineas), parse_mode='HTML')
            return

        if action == 'mod_menu_semana':
            hoy = datetime.now(TZ_AR).date()
            inicio = hoy - timedelta(days=hoy.weekday())
            fin = inicio + timedelta(days=6)
            menus_sem = MenuSemanal.query.filter(
                MenuSemanal.fecha_asignada >= inicio,
                MenuSemanal.fecha_asignada <= fin
            ).order_by(MenuSemanal.fecha_asignada.asc()).all()
            if not menus_sem:
                safe_telegram_send(chat_id, "📅 No hay menú planificado para esta semana.")
                return
            por_dia = defaultdict(list)
            for m in menus_sem:
                clave = f"{m.dia_semana} ({m.fecha_asignada.strftime('%d/%m')})"
                por_dia[clave].append(f"  - {m.tipo_comida}: {m.receta.nombre}")
            lineas = ["📅 <b>Menú de esta Semana:</b>\n"]
            for dia_lbl, items in por_dia.items():
                lineas.append(f"<b>{dia_lbl}</b>")
                lineas.extend(items)
            safe_telegram_send(chat_id, "\n".join(lineas), parse_mode='HTML')
            return

        if action == 'mod_menu_config':
            procesar_menu_config(chat_id)
            return

    # 3. CALLBACKS DE ACCIONES DIRECTAS
    @bot.callback_query_handler(func=lambda call: call.data == 'ver_compras')
    @with_app_context
    def callback_ver_compras(call):
        bot.answer_callback_query(call.id)
        if not is_authorized(call.from_user.id):
            return
        enviar_listas_agrupadas(call.message.chat.id)

    @bot.callback_query_handler(func=lambda call: call.data.startswith('done_tarea_'))
    @with_app_context
    def handle_done_tarea(call):
        tarea_id_str = call.data.replace('done_tarea_', '')
        try:
            tarea_id = int(tarea_id_str)
            tarea = db.session.get(Tarea, tarea_id)
            if not tarea:
                bot.answer_callback_query(call.id, "❌ Tarea no encontrada.")
                return
                
            tarea.completada = True
            db.session.commit()
            
            bot.answer_callback_query(call.id, f"✅ Tarea completada: {tarea.nombre}")
            nuevo_texto = f"{call.message.text}\n\n✅ <i>Completada: {tarea.nombre} ({call.from_user.first_name})</i>"
            try:
                bot.edit_message_text(nuevo_texto, call.message.chat.id, call.message.message_id, reply_markup=None, parse_mode='HTML')
            except Exception:
                safe_telegram_send(call.message.chat.id, f"✅ Tarea completada: <b>{tarea.nombre}</b>", parse_mode='HTML')
        except ValueError:
            bot.answer_callback_query(call.id, "❌ ID inválido.")

    @bot.callback_query_handler(func=lambda call: call.data.startswith('del_evento_'))
    @with_app_context
    def handle_delete_evento(call):
        if not is_authorized(call.from_user.id):
            return
        try:
            ev_id = int(call.data.replace('del_evento_', ''))
            ev = db.session.get(EventoLogistico, ev_id)
            if not ev:
                bot.answer_callback_query(call.id, "❌ Evento no encontrado.")
                return
            titulo = ev.titulo
            db.session.delete(ev)
            db.session.commit()
            bot.answer_callback_query(call.id, "🗑️ Evento eliminado.")
            bot.edit_message_text(f"🗑️ Evento eliminado: <b>{titulo}</b>", call.message.chat.id, call.message.message_id, parse_mode='HTML')
        except Exception as e:
            logging.error(f"Error eliminando evento desde bot: {e}")
            bot.answer_callback_query(call.id, "❌ Error al eliminar.")

    @bot.callback_query_handler(func=lambda call: call.data.startswith('menu_dia_') or call.data.startswith('menu_tipo_') or call.data == 'cancel_menu')
    @with_app_context
    def handle_menu_callback(call):
        if not is_authorized(call.from_user.id):
            return
        bot.answer_callback_query(call.id)
        try:
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        except Exception:
            pass

        if call.data.startswith('menu_dia_'):
            dia = call.data.split('_')[-1].capitalize()
            markup = InlineKeyboardMarkup(row_width=2)
            markup.add(
                InlineKeyboardButton(f"☕ Desayuno ({dia})", callback_data=f"menu_tipo_{dia}_Desayuno"),
                InlineKeyboardButton(f"☀️ Almuerzo ({dia})", callback_data=f"menu_tipo_{dia}_Almuerzo"),
                InlineKeyboardButton(f"🥞 Merienda ({dia})", callback_data=f"menu_tipo_{dia}_Merienda"),
                InlineKeyboardButton(f"🌙 Cena ({dia})", callback_data=f"menu_tipo_{dia}_Cena")
            )
            safe_telegram_send(call.message.chat.id, f"🍽️ Planificando para el **{dia}**.\n¿Qué comida deseas configurar?", reply_markup=markup, parse_mode="Markdown")
            return

        if call.data.startswith('menu_tipo_'):
            partes = call.data.split('_')
            dia, tipo = partes[2], partes[3]
            pending_menu_config[call.message.chat.id] = (dia, tipo)
            safe_telegram_send(call.message.chat.id, f"✍️ Ingresa el nombre de la receta o plato para el **{tipo}** del **{dia}** (ej. 'Milanesas con puré'):", parse_mode="Markdown")
            return

        if call.data == 'cancel_menu':
            pending_menu_config.pop(call.message.chat.id, None)
            safe_telegram_send(call.message.chat.id, "❌ Planificación cancelada.")

    @bot.callback_query_handler(func=lambda call: call.data == 'add_low_stock')
    @with_app_context
    def callback_add_low_stock(call):
        try:
            productos_bajos = Producto.query.filter(Producto.stock_actual <= Producto.stock_minimo, Producto.en_lista == False).all()
            for p in productos_bajos:
                p.en_lista = True
            db.session.commit()
            bot.edit_message_text("✅ Productos agregados a la lista de compras.", call.message.chat.id, call.message.message_id)
        except Exception as e:
            safe_telegram_send(call.message.chat.id, f"❌ Error: {str(e)}")

    @bot.callback_query_handler(func=lambda call: call.data.startswith('comprar_'))
    @with_app_context
    def callback_comprar(call):
        if not is_authorized(call.from_user.id):
            return
        producto_id = int(call.data.split('_')[1])
        producto = db.session.get(Producto, producto_id)
        if not producto:
            return

        producto.en_lista = False
        comercio_id = producto.comercio_id
        nombre_comercio = producto.rel_comercio.nombre if producto.rel_comercio else "Sin Comercio"
        db.session.commit()
        
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
            
        if comercio_id is not None:
            productos_restantes = Producto.query.filter_by(en_lista=True, comercio_id=comercio_id).all()
        else:
            productos_restantes = Producto.query.filter(Producto.en_lista == True, Producto.comercio_id.is_(None)).all()
            
        if productos_restantes:
            markup = telebot.types.InlineKeyboardMarkup()
            for p in productos_restantes:
                boton = telebot.types.InlineKeyboardButton(
                    text=f"⬜ {p.nombre} (Stock: {p.stock_actual})", 
                    callback_data=f"comprar_{p.id}"
                )
                markup.add(boton)
            safe_telegram_send(call.message.chat.id, f"📍 **{nombre_comercio}:**", parse_mode='Markdown', reply_markup=markup)
        else:
            safe_telegram_send(call.message.chat.id, f"✅ ¡Lista de {nombre_comercio} completada!")

    @bot.callback_query_handler(func=lambda call: call.data.startswith('sugerir_'))
    @with_app_context
    def callback_sugerir(call):
        if not is_authorized(call.from_user.id):
            return
        if call.data == 'sugerir_ignorar':
            try:
                bot.delete_message(call.message.chat.id, call.message.message_id)
            except Exception:
                pass
            return
            
        partes = call.data.split('_')
        if len(partes) >= 4 and partes[1] == 'add':
            ids_str = partes[-1]
            ids = [int(id_str) for id_str in ids_str.split(',')]
            
            for p_id in ids:
                producto = db.session.get(Producto, p_id)
                if producto:
                    producto.en_lista = True
            db.session.commit()
            
            try:
                bot.edit_message_text("✅ Productos agregados a tu lista de compras.", chat_id=call.message.chat.id, message_id=call.message.message_id)
            except Exception:
                pass

    # 4. BOTONES DEL MENÚ PRINCIPAL (CADA UNO ABRE SUBMENÚ DE CONSULTA / ACCIÓN)
    @bot.message_handler(regexp=r"(?i)Inventario")
    @with_app_context
    def handle_btn_inventario(message):
        if not is_authorized(message.from_user.id):
            return
        bot.clear_step_handler_by_chat_id(message.chat.id)
        markup = InlineKeyboardMarkup(row_width=1)
        markup.add(
            InlineKeyboardButton("⚠️ Ver stock bajo", callback_data="mod_inv_bajo"),
            InlineKeyboardButton("🔍 Consultar producto", callback_data="mod_inv_buscar"),
            InlineKeyboardButton("✏️ Alta / Baja / Modificar stock", callback_data="mod_inv_modificar")
        )
        safe_telegram_send(message.chat.id, "📦 <b>Inventario</b> — ¿Qué quieres hacer?", reply_markup=markup, parse_mode='HTML')

    @bot.message_handler(regexp=r"(?i)Compras")
    @with_app_context
    def handle_btn_compras(message):
        if not is_authorized(message.from_user.id):
            return
        bot.clear_step_handler_by_chat_id(message.chat.id)
        markup = InlineKeyboardMarkup(row_width=1)
        markup.add(
            InlineKeyboardButton("📋 Ver lista de compras (marcar comprados)", callback_data="mod_comp_ver"),
            InlineKeyboardButton("➕ Agregar productos a la lista", callback_data="mod_comp_agregar"),
            InlineKeyboardButton("⚠️ Sugerir faltantes", callback_data="mod_comp_sugerir")
        )
        safe_telegram_send(message.chat.id, "🛒 <b>Compras</b> — ¿Qué quieres hacer?", reply_markup=markup, parse_mode='HTML')

    @bot.message_handler(regexp=r"(?i)Tareas")
    @with_app_context
    def handle_btn_tareas(message):
        if not is_authorized(message.from_user.id):
            return
        bot.clear_step_handler_by_chat_id(message.chat.id)
        markup = InlineKeyboardMarkup(row_width=1)
        markup.add(
            InlineKeyboardButton("📋 Ver tareas pendientes (y completar)", callback_data="mod_tar_ver"),
            InlineKeyboardButton("➕ Crear nueva tarea", callback_data="mod_tar_crear")
        )
        safe_telegram_send(message.chat.id, "📋 <b>Tareas</b> — ¿Qué quieres hacer?", reply_markup=markup, parse_mode='HTML')

    @bot.message_handler(regexp=r"(?i)Logística")
    @with_app_context
    def handle_btn_logistica(message):
        if not is_authorized(message.from_user.id):
            return
        bot.clear_step_handler_by_chat_id(message.chat.id)
        markup = InlineKeyboardMarkup(row_width=1)
        markup.add(
            InlineKeyboardButton("📅 Ver próximos eventos", callback_data="mod_log_ver"),
            InlineKeyboardButton("➕ Agendar evento", callback_data="mod_log_crear"),
            InlineKeyboardButton("🗑️ Eliminar evento", callback_data="mod_log_borrar")
        )
        safe_telegram_send(message.chat.id, "🚚 <b>Logística</b> — ¿Qué quieres hacer?", reply_markup=markup, parse_mode='HTML')

    @bot.message_handler(regexp=r"(?i)Comidas")
    @with_app_context
    def handle_btn_comidas(message):
        if not is_authorized(message.from_user.id):
            return
        bot.clear_step_handler_by_chat_id(message.chat.id)
        markup = InlineKeyboardMarkup(row_width=1)
        markup.add(
            InlineKeyboardButton("🍽️ Ver menú de hoy", callback_data="mod_menu_hoy"),
            InlineKeyboardButton("📅 Ver menú de la semana", callback_data="mod_menu_semana"),
            InlineKeyboardButton("✏️ Cargar / Modificar comida", callback_data="mod_menu_config")
        )
        safe_telegram_send(message.chat.id, "🍽️ <b>Comidas</b> — ¿Qué quieres hacer?", reply_markup=markup, parse_mode='HTML')

    @bot.message_handler(regexp=r"(?i)Cancelar")
    @with_app_context
    def handle_btn_cancelar(message):
        if not is_authorized(message.from_user.id):
            return
        pending_menu_config.pop(message.chat.id, None)
        bot.clear_step_handler_by_chat_id(message.chat.id)
        enviar_menu_principal(message.chat.id, "Volviendo al menú principal.")

    @bot.message_handler(content_types=['text'])
    @with_app_context
    def handle_catch_all(message):
        if message.chat.id in pending_menu_config:
            dia, tipo = pending_menu_config.pop(message.chat.id)
            guardar_menu_desde_bot(message.chat.id, dia, tipo, message.text.strip())
            return
            
        if not is_authorized(message.from_user.id):
            return
        if message.text.startswith('/'):
            return
        safe_telegram_reply(message, "No entendí ese mensaje. Por favor, usa los botones del menú o envía /ayuda.")


# ==========================================
# STATE MACHINE HANDLERS (DETERMINISTA)
# ==========================================

def enviar_menu_principal(chat_id, texto="Selecciona una opción del menú principal:"):
    markup = ReplyKeyboardMarkup(resize_keyboard=True, one_time_keyboard=False)
    markup.row(KeyboardButton("📦 Inventario"), KeyboardButton("🛒 Compras"))
    markup.row(KeyboardButton("📋 Tareas"), KeyboardButton("🚚 Logística"))
    markup.row(KeyboardButton("🍽️ Comidas"), KeyboardButton("❌ Cancelar"))
    try:
        bot.send_message(chat_id, texto, reply_markup=markup)
    except Exception as e:
        logging.error(f"Error enviando menú principal: {e}")

@with_app_context
def procesar_consulta_inventario(message):
    if not message.text or re.search(r"(?i)Cancelar", message.text):
        bot.clear_step_handler_by_chat_id(message.chat.id)
        enviar_menu_principal(message.chat.id, "❌ Operación cancelada.")
        return
    termino = message.text.strip()
    productos = Producto.query.filter(Producto.nombre.ilike(f"%{termino}%")).order_by(Producto.nombre.asc()).limit(15).all()
    if not productos:
        safe_telegram_send(message.chat.id, f"🔍 No se encontraron productos que coincidan con <b>{termino}</b>.", parse_mode='HTML')
        return
    lineas = [f"🔍 <b>Resultados para '{termino}':</b>\n"]
    for p in productos:
        ubi = p.rel_ubicacion.nombre if p.rel_ubicacion else "Sin asignar"
        estado = " ⚠️" if p.stock_actual <= p.stock_minimo else ""
        lineas.append(f"• <b>{p.nombre}</b>: {p.stock_actual} {p.unidad_medida} (Mín: {p.stock_minimo}) — 📍 {ubi}{estado}")
    safe_telegram_send(message.chat.id, "\n".join(lineas), parse_mode='HTML')

@with_app_context
def procesar_agregar_compras(message):
    if not message.text or re.search(r"(?i)Cancelar", message.text):
        bot.clear_step_handler_by_chat_id(message.chat.id)
        enviar_menu_principal(message.chat.id, "❌ Operación cancelada.")
        return
    raw_items = re.split(r'[\n,]+', message.text)
    nombres = [n.strip() for n in raw_items if n.strip()]
    if not nombres:
        safe_telegram_send(message.chat.id, "⚠️ No detecté ningún producto válido.")
        return

    agregados = []
    for nombre in nombres:
        prod = Producto.query.filter(Producto.nombre.ilike(f"%{nombre}%")).first()
        if prod:
            prod.en_lista = True
            agregados.append(prod.nombre)
        else:
            nuevo = Producto(
                nombre=nombre.capitalize(),
                stock_actual=0.0,
                stock_minimo=1.0,
                unidad_medida='unidades',
                en_lista=True,
                es_temporal=True
            )
            db.session.add(nuevo)
            agregados.append(f"{nuevo.nombre} (temporal)")
    db.session.commit()
    safe_telegram_send(message.chat.id, "🛒 <b>Agregados a la lista de compras:</b>\n• " + "\n• ".join(agregados), parse_mode='HTML')

@with_app_context
def procesar_estado_inventario(message):
    if not message.text or re.search(r"(?i)Cancelar", message.text):
        bot.clear_step_handler_by_chat_id(message.chat.id)
        enviar_menu_principal(message.chat.id, "❌ Operación cancelada.")
        return
    try:
        linea = message.text.strip()
        partes = [p.strip() for p in linea.split('-')]
        if len(partes) < 3:
            raise ValueError("Faltan datos en la instrucción.")
        
        accion = partes[0].lower()
        if accion not in ["alta", "baja", "modificar"]:
            raise ValueError(f"Acción '{accion}' no permitida.")
            
        nombre_prod = partes[1]
        cantidad = float(partes[2])
        
        producto = Producto.query.filter(Producto.nombre.ilike(f"%{nombre_prod}%")).first()
        if not producto:
            if accion == "alta":
                producto = Producto(nombre=nombre_prod, stock_actual=cantidad, stock_minimo=1)
                db.session.add(producto)
                db.session.commit()
                enviar_menu_principal(message.chat.id, f"✅ Producto '{nombre_prod}' creado con stock {cantidad}.")
                return
            else:
                raise ValueError(f"No existe el producto '{nombre_prod}' para hacer {accion}.")
        
        if accion == "alta":
            producto.stock_actual += cantidad
        elif accion == "baja":
            producto.stock_actual = max(0, producto.stock_actual - cantidad)
        elif accion == "modificar":
            producto.stock_actual = cantidad
            
        db.session.commit()
        enviar_menu_principal(message.chat.id, f"✅ Inventario actualizado. Stock de '{producto.nombre}' es ahora {producto.stock_actual}.")
    except ValueError as ve:
        msg = bot.send_message(message.chat.id, f"⚠️ Error: {ve}\n\nVuelve a enviarme los datos con el formato:\n\nAcción - Producto - Cantidad")
        bot.register_next_step_handler(msg, procesar_estado_inventario)
    except Exception as e:
        bot.send_message(message.chat.id, f"❌ Error interno: {e}")
        enviar_menu_principal(message.chat.id)

@with_app_context
def procesar_estado_tareas(message):
    if not message.text or re.search(r"(?i)Cancelar", message.text):
        bot.clear_step_handler_by_chat_id(message.chat.id)
        enviar_menu_principal(message.chat.id, "❌ Operación cancelada.")
        return
    try:
        partes = [p.strip() for p in message.text.split('-')]
        if len(partes) < 4:
            raise ValueError("Debes proveer los 4 campos obligatorios.")
        
        nombre_tarea = partes[0]
        prioridad = partes[1].capitalize()
        if prioridad not in ["Alta", "Media", "Baja"]:
            raise ValueError("Prioridad inválida.")
            
        vencimiento_str = partes[2]
        try:
            dia, mes = map(int, vencimiento_str.split('/'))
            año_actual = datetime.now(TZ_AR).year
            fecha_vencimiento = date(año_actual, mes, dia)
        except Exception:
            raise ValueError("Fecha inválida. Debe ser DD/MM.")
            
        asignados_str = partes[3]
        usuarios_casa = _get_usuarios_casa(message.from_user.id)
        usuarios_asignar = []
        if asignados_str.lower() == "todos":
            usuarios_asignar = usuarios_casa
        else:
            nombres = [n.strip().lower() for n in asignados_str.split(',')]
            for n in nombres:
                u = next((usr for usr in usuarios_casa if n in usr.username.lower()), None)
                if u:
                    usuarios_asignar.append(u)
                else:
                    raise ValueError(f"No encontré al usuario '{n}' en esta casa.")
        
        if not usuarios_asignar:
            raise ValueError("No se especificaron usuarios válidos para asignar.")
            
        nueva_tarea = Tarea(
            nombre=nombre_tarea,
            tipo_frecuencia='dias',
            valor_frecuencia='0',
            prioridad=prioridad,
            fecha_programada=fecha_vencimiento
        )
        nueva_tarea.usuarios.extend(usuarios_asignar)
        db.session.add(nueva_tarea)
        db.session.commit()
        
        asignados_nombres = ", ".join([u.username for u in usuarios_asignar])
        enviar_menu_principal(message.chat.id, f"✅ Tarea '{nombre_tarea}' creada para {asignados_nombres}. Vence el {fecha_vencimiento.strftime('%d/%m')}.")
    except ValueError as ve:
        msg = bot.send_message(message.chat.id, f"⚠️ Error: {ve}\n\nVuelve a intentarlo con el formato:\n\nTarea - Prioridad - Vencimiento (DD/MM) - Asignado_a")
        bot.register_next_step_handler(msg, procesar_estado_tareas)
    except Exception as e:
        bot.send_message(message.chat.id, f"❌ Error interno: {e}")
        enviar_menu_principal(message.chat.id)

@with_app_context
def procesar_estado_logistica(message):
    if not message.text or re.search(r"(?i)Cancelar", message.text):
        bot.clear_step_handler_by_chat_id(message.chat.id)
        enviar_menu_principal(message.chat.id, "❌ Operación cancelada.")
        return
    try:
        partes = [p.strip() for p in message.text.split('-')]
        if len(partes) < 4:
            raise ValueError("Debes proveer los 4 campos obligatorios.")
        
        titulo = partes[0]
        fecha_str = partes[1]
        hora_str = partes[2]
        try:
            dia, mes = map(int, fecha_str.split('/'))
            hora, minuto = map(int, hora_str.split(':'))
            año_actual = datetime.now(TZ_AR).year
            fecha_inicio = datetime(año_actual, mes, dia, hora, minuto)
        except Exception:
            raise ValueError("Fecha u hora inválida. Debe ser DD/MM y HH:MM.")
            
        asignados_str = partes[3]
        usuarios_casa = _get_usuarios_casa(message.from_user.id)
        usuarios_asignar = []
        if asignados_str.lower() == "todos":
            usuarios_asignar = usuarios_casa
        else:
            nombres = [n.strip().lower() for n in asignados_str.split(',')]
            for n in nombres:
                u = next((usr for usr in usuarios_casa if n in usr.username.lower()), None)
                if u:
                    usuarios_asignar.append(u)
                else:
                    raise ValueError(f"No encontré al usuario '{n}' en esta casa.")
        
        if not usuarios_asignar:
            raise ValueError("No se especificaron usuarios válidos para asignar.")
            
        usuario_creador = Usuario.query.filter_by(telegram_chat_id=str(message.from_user.id)).first()
        nuevo_evento = EventoLogistico(
            titulo=titulo,
            fecha_inicio=fecha_inicio,
            fecha_fin=fecha_inicio + timedelta(hours=1),
            creador_id=usuario_creador.id if usuario_creador else usuarios_asignar[0].id,
            casa_id=usuario_creador.casa_activa_id if usuario_creador else None,
            asignado_id=usuarios_asignar[0].id if usuarios_asignar else None,
            descripcion=f"Asignado a: {', '.join([u.username for u in usuarios_asignar])}"
        )
        db.session.add(nuevo_evento)
        db.session.commit()
        
        enviar_menu_principal(message.chat.id, f"✅ Evento logístico '{titulo}' creado exitosamente para el {fecha_inicio.strftime('%d/%m a las %H:%M')}.")
    except ValueError as ve:
        msg = bot.send_message(message.chat.id, f"⚠️ Error: {ve}\n\nVuelve a intentarlo con el formato:\n\nTítulo - Fecha (DD/MM) - Hora (HH:MM) - Asignado_a")
        bot.register_next_step_handler(msg, procesar_estado_logistica)
    except Exception as e:
        bot.send_message(message.chat.id, f"❌ Error interno: {e}")
        enviar_menu_principal(message.chat.id)
