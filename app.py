import logging
import os
import sys
import pytz
from datetime import datetime, timedelta
from contextvars import ContextVar
from dotenv import load_dotenv
from flask import Flask, request, jsonify, redirect, url_for, session
from flask_login import current_user
from sqlalchemy import event, bindparam
from sqlalchemy.orm import with_loader_criteria
from telebot import apihelper

from extensions import db, login_manager, csrf, migrate, bot

bot_tenant_var = ContextVar('bot_tenant_var', default=None)

def get_current_tenant_id():
    tenant_id = None
    try:
        if request:
            if session.get('current_casa_id'):
                tenant_id = int(session['current_casa_id'])
            elif current_user and current_user.is_authenticated and current_user.casa_activa_id:
                tenant_id = int(current_user.casa_activa_id)
    except Exception:
        pass
        
    if not tenant_id:
        val = bot_tenant_var.get()
        if val:
            tenant_id = int(val)
        
    return tenant_id if tenant_id else -1

tenant_param = bindparam('tenant_id', callable_=get_current_tenant_id)

# ==========================================
# 1. CONFIGURACIÓN E INICIALIZACIÓN
# ==========================================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] [%(threadName)s] %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)

load_dotenv()

app = Flask(__name__)
csrf.init_app(app)
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'default-homestock-secret-key')
app.config['SQLALCHEMY_DATABASE_URI'] = os.getenv('DATABASE_URL', 'sqlite:///homestock.db')
if app.config['SQLALCHEMY_DATABASE_URI'].startswith("postgres"):
    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
        'pool_pre_ping': True,
        'pool_recycle': 300,
    }
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db.init_app(app)
with app.app_context():
    @event.listens_for(db.session, "do_orm_execute")
    def _do_orm_execute(orm_execute_state):
        if not (orm_execute_state.is_select or orm_execute_state.is_update or orm_execute_state.is_delete):
            return
        orm_execute_state.statement = orm_execute_state.statement.options(
            with_loader_criteria(
                db.Model,
                lambda cls: cls.casa_id == tenant_param if hasattr(cls, 'casa_id') and cls.__name__ not in ['Casa', 'Usuario', 'UsuarioCasa', 'EventoLogistico'] else True,
                include_aliases=True
            )
        )
        
    @event.listens_for(db.mapper, "before_insert")
    def receive_before_insert(mapper, connection, target):
        if hasattr(target, 'casa_id') and target.__class__.__name__ not in ['Casa', 'Usuario', 'UsuarioCasa', 'EventoLogistico']:
            if not target.casa_id:
                t_id = get_current_tenant_id()
                if t_id > 0:
                    target.casa_id = t_id

migrate.init_app(app, db)

login_manager.init_app(app)
login_manager.login_view = 'auth.login_page'

from models.database import Usuario, Tarea, Producto, EventoLogistico

@login_manager.user_loader
def load_user(user_id):
    return db.session.get(Usuario, int(user_id))

TELEGRAM_TOKEN = os.getenv('TELEGRAM_TOKEN', '')
TELEGRAM_GROUP_ID = os.getenv('TELEGRAM_GROUP_ID')
TELEGRAM_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID', '')
ADMIN_CHAT_ID = os.getenv('ADMIN_CHAT_ID', TELEGRAM_GROUP_ID)
CHAT_ID = TELEGRAM_CHAT_ID

apihelper.READ_TIMEOUT = 120
apihelper.CONNECT_TIMEOUT = 120

# ==========================================
# 2. CONTROL DE ACCESO Y MULTI-TENANT
# ==========================================
@app.before_request
def require_login():
    allowed_routes = ['auth.login_page', 'auth.register_page', 'casas.unirse_por_link', 'static', 'main.tv_dashboard', 'main.get_tv_data']
    if request.endpoint not in allowed_routes and not current_user.is_authenticated:
        if request.path.startswith('/api/'):
            return jsonify({'error': 'Unauthorized'}), 401
        return redirect(url_for('auth.login_page'))
        
    if current_user.is_authenticated and not getattr(current_user, 'is_tablet', False):
        casas_aceptadas = [r.casa_id for r in current_user.casas_rel if r.estado_invitacion == 'aceptada']
        current_casa = session.get('current_casa_id') or current_user.casa_activa_id
        
        if current_casa not in casas_aceptadas:
            current_casa = casas_aceptadas[0] if casas_aceptadas else None
            if current_casa:
                session['current_casa_id'] = current_casa
                if current_user.casa_activa_id != current_casa:
                    current_user.casa_activa_id = current_casa
                    db.session.commit()
            else:
                session.pop('current_casa_id', None)
                if current_user.casa_activa_id is not None:
                    current_user.casa_activa_id = None
                    db.session.commit()
        elif session.get('current_casa_id') != current_casa:
            session['current_casa_id'] = current_casa
            
        allowed_sin_casa = [
            'casas.gestionar_casas', 'casas.seleccionar', 'casas.nueva',
            'casas.unirse_por_link', 'casas.buscar_casas', 'casas.solicitar_union',
            'casas.cancelar_solicitud', 'casas.responder_solicitud',
            'auth.logout', 'auth.perfil', 'static'
        ]
        if not session.get('current_casa_id') and request.endpoint not in allowed_sin_casa and not request.path.startswith('/api/'):
            return redirect(url_for('casas.gestionar_casas'))

    if current_user.is_authenticated and getattr(current_user, 'is_tablet', False):
        allowed_tablet_endpoints = [
            'main.tablet_dashboard', 
            'main.get_tablet_data', 
            'tareas.completar_tarea',
            'inventario.actualizar_estado_lista',
            'inventario.consumir_rapido',
            'inventario.actualizar_stock',
            'menus.agregar_menu_manual',
            'logistica.api_logistica_post',
            'auth.logout',
            'static'
        ]
        if request.endpoint not in allowed_tablet_endpoints:
            return redirect(url_for('main.tablet_dashboard'))

@app.context_processor
def inject_pending_requests():
    if not current_user.is_authenticated or getattr(current_user, 'is_tablet', False):
        return {'pending_join_requests_count': 0}
    from models.database import UsuarioCasa
    admin_casa_ids = [
        r.casa_id for r in current_user.casas_rel
        if r.rol == 'admin' and r.estado_invitacion == 'aceptada'
    ]
    if not admin_casa_ids:
        return {'pending_join_requests_count': 0}
    count = UsuarioCasa.query.filter(
        UsuarioCasa.casa_id.in_(admin_casa_ids),
        UsuarioCasa.estado_invitacion == 'pendiente'
    ).count()
    return {'pending_join_requests_count': count}

# ==========================================
# 3. TAREAS PROGRAMADAS (USADAS POR SCHEDULER)
# ==========================================
from services.bot_telegram import enviar_al_usuario, safe_telegram_send

def check_tareas_pendientes():
    with app.app_context():
        from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
        hoy = datetime.now().date()
        tareas = Tarea.query.filter_by(completada=False).all()
        for t in tareas:
            vencida = False
            es_manana = False
            
            proxima = t.fecha_programada or t.fecha_ultima_ejecucion
            if not proxima:
                continue
            
            if hoy >= proxima:
                vencida = True
            elif proxima == hoy + timedelta(days=1):
                es_manana = True
                
            if vencida or es_manana:
                for u in t.usuarios:
                    if not u.recibir_recordatorios_tareas:
                        continue
                        
                    markup = InlineKeyboardMarkup()
                    markup.add(InlineKeyboardButton("✅ Completar", callback_data=f"done_tarea_{t.id}"))
                    
                    if vencida:
                        enviar_al_usuario(u.id, f"📅 <b>Recordatorio de Tarea</b>\n\nHola {u.username}, hoy te toca encargarte de: <b>{t.nombre}</b>.\n\nCuando la termines, pulsa el botón de abajo o márcala como completada en la web.", reply_markup=markup)
                    elif es_manana:
                        enviar_al_usuario(u.id, f"📅 <b>Aviso Anticipado</b>\n\nHola {u.username}, te recuerdo que <b>mañana</b> debes encargarte de: <b>{t.nombre}</b>.", reply_markup=markup)

def check_low_stock():
    with app.app_context():
        from models.database import ConfiguracionGlobal
        config = ConfiguracionGlobal.query.first()
        
        hora_alerta = config.hora_alerta_stock if config and config.hora_alerta_stock else "10:00"
        tz = pytz.timezone('America/Argentina/Buenos_Aires')
        now = datetime.now(tz)
        if now.strftime("%H:%M") != hora_alerta:
            return
            
        grupo_id = config.grupo_principal_telegram_id if config and config.grupo_principal_telegram_id else ADMIN_CHAT_ID
        
        productos_bajos = Producto.query.filter(Producto.stock_actual <= Producto.stock_minimo, Producto.en_lista == False).all()
        if productos_bajos and grupo_id:
            from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
            nombres = [p.nombre for p in productos_bajos]
            mensaje = f"⚠️ Atención: Te estás quedando sin: {', '.join(nombres)}. ¿Los agrego a la lista de compras?"
            markup = InlineKeyboardMarkup()
            markup.add(InlineKeyboardButton("✅ Agregar todos a la lista", callback_data="add_low_stock"))
            safe_telegram_send(grupo_id, mensaje, reply_markup=markup)

def enviar_resumen_matutino():
    with app.app_context():
        from models.database import ConfiguracionGlobal
        tz = pytz.timezone('America/Argentina/Buenos_Aires')
        hoy = datetime.now(tz).date()
        
        eventos = EventoLogistico.query.filter(
            db.func.date(EventoLogistico.fecha_inicio) == hoy
        ).order_by(EventoLogistico.fecha_inicio.asc()).all()
        
        if not eventos:
            return
            
        mensaje = "🌅 ¡Buen día! Logística para hoy:\n"
        for ev in eventos:
            hora = ev.fecha_inicio.strftime("%H:%M")
            mensaje += f"- {hora}hs: {ev.titulo}\n"
            
        app_url = os.getenv('APP_URL', 'http://localhost:5000')
        from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
        markup = InlineKeyboardMarkup()
        markup.add(InlineKeyboardButton("Ver calendario web", url=f"{app_url}/logistica"))
        
        config = ConfiguracionGlobal.query.first()
        grupo_id = config.grupo_principal_telegram_id if config and config.grupo_principal_telegram_id else ADMIN_CHAT_ID
        if grupo_id:
            safe_telegram_send(grupo_id, mensaje, reply_markup=markup)
            
        usuarios = Usuario.query.filter_by(recibir_resumen_matutino=True).all()
        for u in usuarios:
            if u.telegram_chat_id and u.telegram_chat_id != grupo_id:
                enviar_al_usuario(u.id, mensaje, reply_markup=markup)

def cleanup_pending_commands():
    """Limpia los estados de planificación de menú pendientes en el bot."""
    from services.bot_telegram import pending_menu_config
    pending_menu_config.clear()

def seed_suscripciones():
    """Inyecta suscripciones deportivas iniciales si la tabla está vacía y elimina duplicados."""
    with app.app_context():
        from models.database import SuscripcionDeporte
        import sqlalchemy
        try:
            try:
                db.session.execute(sqlalchemy.text("""
                    DELETE FROM suscripciones_deporte a USING suscripciones_deporte b
                    WHERE a.id > b.id AND a.usuario_id = b.usuario_id AND a.external_api_id = b.external_api_id
                """))
                db.session.commit()
            except Exception:
                db.session.rollback()

            count = db.session.execute(sqlalchemy.text("SELECT COUNT(*) FROM suscripciones_deporte")).scalar()
            if count and count > 0:
                return
            
            admin = Usuario.query.filter_by(is_admin=True).first()
            if not admin:
                admin = Usuario.query.first()
            if not admin:
                logging.warning("[Seed] No hay usuarios para asignar suscripciones deportivas.")
                return
            
            seeds = [
                {'nombre': 'San Lorenzo', 'external_api_id': '135173', 'tipo': 'equipo', 'color': '#0a1f44'},
                {'nombre': 'River Plate', 'external_api_id': '135171', 'tipo': 'equipo', 'color': '#e60000'},
                {'nombre': 'Scuderia Ferrari HP', 'external_api_id': '134806', 'tipo': 'equipo', 'color': '#ff2800'},
                {'nombre': 'Argentina', 'external_api_id': '134509', 'tipo': 'equipo', 'color': '#75aadb'},
                {'nombre': 'Bayern Munich', 'external_api_id': '133664', 'tipo': 'equipo', 'color': '#dc052d'},
                {'nombre': 'Chelsea', 'external_api_id': '133610', 'tipo': 'equipo', 'color': '#034694'},
                {'nombre': 'Formula 1', 'external_api_id': '4370', 'tipo': 'liga', 'color': '#e10600'},
                {'nombre': 'UEFA Champions League', 'external_api_id': '4480', 'tipo': 'liga', 'color': '#0e1e5b'},
                {'nombre': 'NBA', 'external_api_id': '4387', 'tipo': 'liga', 'color': '#c9082a'},
            ]
            
            for s in seeds:
                db.session.add(SuscripcionDeporte(
                    usuario_id=admin.id, 
                    casa_id=admin.casa_activa_id,
                    **s
                ))
            
            db.session.commit()
            logging.info(f"[Seed] {len(seeds)} suscripciones deportivas inyectadas para {admin.username}.")
        except sqlalchemy.exc.ProgrammingError:
            db.session.rollback()
            logging.info("[Seed] La tabla SuscripcionDeporte no existe aún, saltando inyección de datos.")
        except Exception as e:
            db.session.rollback()
            logging.warning(f"[Seed] Error inyectando datos semilla: {e}")

def sync_eventos_deportivos_job():
    """Wrapper para ejecutar la sincronización deportiva desde el scheduler."""
    from services.api_eventos import sync_eventos_deportivos
    sync_eventos_deportivos(app)

# ==========================================
# 4. REGISTRO DE BLUEPRINTS Y BOT
# ==========================================
from routes import register_blueprints
register_blueprints(app)

from services.bot_telegram import registrar_handlers
if bot:
    registrar_handlers(bot, app)

RUN_MODE = os.environ.get('RUN_MODE', 'web')
if RUN_MODE in ('monolith', 'web'):
    seed_suscripciones()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000, debug=False, use_reloader=False)
