// ==========================================
// 1. DASHBOARD & CALENDARIO UNIFICADO
// ==========================================
let globalCalendarInstance = null;
let activeCalendarLayer = 'todo';

const CALENDAR_SOURCES = {
    tareas: {
        id: 'tareas',
        url: '/api/calendario_tareas',
        color: '#0d6efd',
        textColor: '#ffffff'
    },
    menus: {
        id: 'menus',
        url: '/api/menus/eventos',
        color: '#f59e0b',
        textColor: '#ffffff'
    },
    eventos: {
        id: 'eventos',
        url: '/api/logistica/eventos',
        color: '#7c3aed',
        textColor: '#ffffff'
    }
};

function initDashboard() {
    initGlobalCalendar();
}

function initGlobalCalendar() {
    const calendarEl = document.getElementById('global-calendar');
    if (!calendarEl || typeof FullCalendar === 'undefined') return;
    if (globalCalendarInstance) return;

    const isMobile = window.innerWidth < 768;

    globalCalendarInstance = new FullCalendar.Calendar(calendarEl, {
        locale: 'es',
        initialView: isMobile ? 'listWeek' : 'dayGridMonth',
        height: 'auto',
        firstDay: 1,
        headerToolbar: isMobile
            ? {
                left: 'prev,next',
                center: 'title',
                right: 'dayGridMonth,listWeek'
              }
            : {
                left: 'prev,next today',
                center: 'title',
                right: 'dayGridMonth,timeGridWeek,listWeek'
              },
        buttonText: {
            today: 'Hoy',
            month: 'Mes',
            week: 'Semana',
            list: 'Lista'
        },
        noEventsText: 'No hay actividades programadas en este período.',
        eventSources: [
            CALENDAR_SOURCES.tareas,
            CALENDAR_SOURCES.menus,
            CALENDAR_SOURCES.eventos
        ],
        eventClick: function(info) {
            info.jsEvent.preventDefault();
            abrirModalCalDetalle(info.event);
        }
    });

    globalCalendarInstance.render();
}

window.cambiarCapaCalendario = function(capa) {
    if (!globalCalendarInstance) return;
    activeCalendarLayer = capa;

    document.querySelectorAll('.calendar-filter-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.layer === capa);
    });

    const legend = document.getElementById('calendar-legend');
    if (legend) {
        legend.style.display = (capa === 'todo') ? 'flex' : 'none';
    }

    globalCalendarInstance.getEventSources().forEach(src => src.remove());

    if (capa === 'todo') {
        globalCalendarInstance.addEventSource(CALENDAR_SOURCES.tareas);
        globalCalendarInstance.addEventSource(CALENDAR_SOURCES.menus);
        globalCalendarInstance.addEventSource(CALENDAR_SOURCES.eventos);
    } else if (CALENDAR_SOURCES[capa]) {
        globalCalendarInstance.addEventSource(CALENDAR_SOURCES[capa]);
    }
};

function abrirModalCalDetalle(event) {
    const modal = document.getElementById('modal-cal-detalle');
    if (!modal) return;

    const props = event.extendedProps || {};
    const sourceId = event.source ? event.source.id : '';

    let tipoLabel = '📅 Evento';
    let linkHref = '/logistica';
    let extra = '';

    if (sourceId === 'tareas' || props.tarea_id) {
        tipoLabel = '🧹 Tarea';
        linkHref = '/tareas';
        extra = props.completada ? 'Estado: Completada ✅' : 'Estado: Pendiente ⏳';
    } else if (sourceId === 'menus' || props.tipo_comida) {
        tipoLabel = `🍽️ Menú (${props.tipo_comida || 'Comida'})`;
        linkHref = '/menus';
        extra = props.dia_semana ? `Día asignado: ${props.dia_semana}` : '';
    } else {
        tipoLabel = '🚚 Evento Logístico';
        linkHref = '/logistica';
        if (props.frecuencia && props.frecuencia !== 'none') {
            extra = `Repetición: ${props.frecuencia}`;
        }
    }

    const startDate = event.start;
    let fechaTexto = '';
    if (startDate) {
        const opcionesFecha = { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' };
        fechaTexto = startDate.toLocaleDateString('es-AR', opcionesFecha);
        fechaTexto = fechaTexto.charAt(0).toUpperCase() + fechaTexto.slice(1);
        if (!event.allDay) {
            const hora = startDate.toLocaleTimeString('es-AR', { hour: '2-digit', minute: '2-digit' });
            fechaTexto += ` · ${hora} hs`;
        }
    }

    document.getElementById('cal-det-badge').textContent = tipoLabel;
    document.getElementById('cal-det-titulo').textContent = event.title;
    document.getElementById('cal-det-fecha').textContent = fechaTexto;
    const extraEl = document.getElementById('cal-det-extra');
    extraEl.textContent = extra;
    extraEl.style.display = extra ? 'block' : 'none';
    document.getElementById('cal-det-link').setAttribute('href', linkHref);

    modal.classList.remove('oculto');
}

window.cerrarModalCalDetalle = function() {
    const modal = document.getElementById('modal-cal-detalle');
    if (modal) modal.classList.add('oculto');
};

// ==========================================
// 2. HELPERS COMPARTIDOS (Usado en Compras)
// ==========================================
async function fetchDashboardStats() {
    try {
        const response = await fetch('/api/dashboard_stats');
        const data = await response.json();

        const dashMapa = document.getElementById('dash-mapa-compras');
        if (dashMapa) {
            dashMapa.innerHTML = '';
            if (!data.compras_por_comercio || data.compras_por_comercio.length === 0) {
                dashMapa.innerHTML = `<p style="text-align: center; color: var(--text-secondary); margin-top: 2rem; grid-column: 1 / -1;">No hay compras pendientes</p>`;
            } else {
                data.compras_por_comercio.forEach(c => {
                    const div = document.createElement('div');
                    div.className = 'comercio-card';
                    div.style.cursor = 'pointer';
                    div.dataset.comercio = c.comercio;
                    div.innerHTML = `
                        <div class="comercio-card-title">${escapeHTML(c.comercio)}</div>
                        <div class="comercio-card-count">${c.cantidad}</div>
                    `;
                    div.addEventListener('click', () => {
                        document.querySelectorAll('.comercio-card').forEach(el => el.classList.remove('active'));
                        div.classList.add('active');

                        document.querySelectorAll('.board-column').forEach(col => {
                            col.style.display = (col.dataset.comercio === c.comercio) ? 'block' : 'none';
                        });

                        const btnMostrarTodo = document.getElementById('btnMostrarTodo');
                        if (btnMostrarTodo) btnMostrarTodo.style.display = 'inline-block';
                    });
                    dashMapa.appendChild(div);
                });
            }
        }
    } catch (error) {
        console.error('Error fetching dashboard stats:', error);
    }
}

document.addEventListener('DOMContentLoaded', function() {
    if (document.getElementById('global-calendar')) {
        initGlobalCalendar();
    }
});
