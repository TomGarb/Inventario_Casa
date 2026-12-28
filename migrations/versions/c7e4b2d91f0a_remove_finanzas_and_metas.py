"""remove_finanzas_and_metas

Revision ID: c7e4b2d91f0a
Revises: a3c891f7d24b
Create Date: 2026-12-28 19:15:00.000000

"""
import json
from alembic import op
import sqlalchemy as sa

revision = 'c7e4b2d91f0a'
down_revision = 'a3c891f7d24b'
branch_labels = None
depends_on = None

DEFAULT_WIDGETS = '["inventario","compras","tareas","logistica","menus","mascotas"]'
REMOVED_WIDGETS = {"finanzas", "metricas"}


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_tables = set(inspector.get_table_names())

    # En PostgreSQL, quitar política RLS de gastos antes de eliminar la tabla
    if bind.dialect.name == 'postgresql' and 'gastos' in existing_tables:
        op.execute('DROP POLICY IF EXISTS aislar_casa ON gastos;')

    # Eliminar tablas en orden seguro de llaves foráneas
    for table_name in ('detalle_gastos', 'division_gastos', 'gastos', 'metas_ahorro'):
        if table_name in existing_tables:
            op.drop_table(table_name)

    # Actualizar default de widgets_dashboard y limpiar widgets eliminados en usuarios existentes
    if 'usuarios' in existing_tables:
        with op.batch_alter_table('usuarios', schema=None) as batch_op:
            batch_op.alter_column(
                'widgets_dashboard',
                existing_type=sa.Text(),
                server_default=DEFAULT_WIDGETS,
            )

        rows = bind.execute(sa.text("SELECT id, widgets_dashboard FROM usuarios")).fetchall()
        for user_id, raw_widgets in rows:
            if not raw_widgets:
                continue
            try:
                widgets = json.loads(raw_widgets)
                if isinstance(widgets, list):
                    cleaned = [w for w in widgets if w not in REMOVED_WIDGETS]
                    if cleaned != widgets:
                        bind.execute(
                            sa.text("UPDATE usuarios SET widgets_dashboard = :w WHERE id = :id"),
                            {"w": json.dumps(cleaned), "id": user_id},
                        )
            except Exception:
                pass


def downgrade():
    op.create_table(
        'metas_ahorro',
        sa.Column('casa_id', sa.Integer(), nullable=True),
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('nombre', sa.String(length=100), nullable=False),
        sa.Column('monto_objetivo', sa.Float(), nullable=False),
        sa.Column('monto_actual', sa.Float(), nullable=True),
        sa.Column('fecha_limite', sa.Date(), nullable=True),
        sa.Column('icono', sa.String(length=50), nullable=True),
        sa.Column('completada', sa.Boolean(), nullable=True),
        sa.ForeignKeyConstraint(['casa_id'], ['casas.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'gastos',
        sa.Column('casa_id', sa.Integer(), nullable=True),
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('usuario_id', sa.Integer(), nullable=False),
        sa.Column('monto', sa.Float(), nullable=False),
        sa.Column('descripcion', sa.String(length=200), nullable=False),
        sa.Column('fecha', sa.Date(), nullable=False),
        sa.Column('imagen_ticket_url', sa.String(length=500), nullable=True),
        sa.ForeignKeyConstraint(['casa_id'], ['casas.id']),
        sa.ForeignKeyConstraint(['usuario_id'], ['usuarios.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'detalle_gastos',
        sa.Column('casa_id', sa.Integer(), nullable=True),
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('gasto_id', sa.Integer(), nullable=False),
        sa.Column('descripcion', sa.String(length=200), nullable=False),
        sa.Column('cantidad', sa.Float(), nullable=True),
        sa.Column('precio_unitario', sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(['casa_id'], ['casas.id']),
        sa.ForeignKeyConstraint(['gasto_id'], ['gastos.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'division_gastos',
        sa.Column('casa_id', sa.Integer(), nullable=True),
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('gasto_id', sa.Integer(), nullable=False),
        sa.Column('usuario_id', sa.Integer(), nullable=False),
        sa.Column('monto_adeudado', sa.Float(), nullable=False),
        sa.Column('esta_pagado', sa.Boolean(), nullable=True),
        sa.ForeignKeyConstraint(['casa_id'], ['casas.id']),
        sa.ForeignKeyConstraint(['gasto_id'], ['gastos.id']),
        sa.ForeignKeyConstraint(['usuario_id'], ['usuarios.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    if op.get_bind().dialect.name == 'postgresql':
        op.execute('ALTER TABLE gastos ENABLE ROW LEVEL SECURITY;')
        op.execute('ALTER TABLE gastos FORCE ROW LEVEL SECURITY;')
        op.execute("CREATE POLICY aislar_casa ON gastos USING (casa_id = NULLIF(current_setting('app.current_casa_id', TRUE), '')::integer);")

    with op.batch_alter_table('usuarios', schema=None) as batch_op:
        batch_op.alter_column(
            'widgets_dashboard',
            existing_type=sa.Text(),
            server_default='["inventario","compras","finanzas","tareas","logistica","menus","metricas","mascotas"]',
        )
