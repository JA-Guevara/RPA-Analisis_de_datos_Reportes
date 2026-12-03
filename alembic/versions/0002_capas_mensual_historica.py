from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = '0002_capas_mensual_historica'
down_revision = '0001_baseline'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'hist_ventas_bi',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('ejercicio', sa.Integer(), nullable=True),
        sa.Column('sociedad', sa.Integer(), nullable=True),
        sa.Column('organizacion_ventas', sa.Integer(), nullable=True),
        sa.Column('centro', sa.String(length=20), nullable=True),
        sa.Column('division', sa.String(length=20), nullable=True),
        sa.Column('oficina_ventas', sa.String(length=20), nullable=True),
        sa.Column('canal_distribucion', sa.Integer(), nullable=True),
        sa.Column('sector', sa.String(length=10), nullable=True),
        sa.Column('numero_cuenta', sa.BigInteger(), nullable=True),
        sa.Column('centro_beneficio', sa.String(length=50), nullable=True),
        sa.Column('material', sa.BigInteger(), nullable=True),
        sa.Column('unidad_medida_base', sa.String(length=10), nullable=True),
        sa.Column('periodo_contable', sa.Integer(), nullable=True),
        sa.Column('clave_pais', sa.String(length=10), nullable=True),
        sa.Column('region_sap', sa.String(length=10), nullable=True),
        sa.Column('poblacion_sap', sa.String(length=100), nullable=True),
        sa.Column('grupo_vendedores', sa.String(length=20), nullable=True),
        sa.Column('pagador', sa.BigInteger(), nullable=True),
        sa.Column('emisor_solicitante', sa.BigInteger(), nullable=True),
        sa.Column('customer_bill_to', sa.BigInteger(), nullable=True),
        sa.Column('destinatario', sa.BigInteger(), nullable=True),
        sa.Column('grupo_clientes_2', sa.String(length=10), nullable=True),
        sa.Column('atributo_6', sa.String(length=20), nullable=True),
        sa.Column('atributo_7', sa.String(length=20), nullable=True),
        sa.Column('atributo_10', sa.String(length=20), nullable=True),
        sa.Column('clase_factura', sa.String(length=20), nullable=True),
        sa.Column('nombre_usuario', sa.String(length=50), nullable=True),
        sa.Column('texto', sa.String(length=250), nullable=True),
        sa.Column('numero_documento', sa.BigInteger(), nullable=True),
        sa.Column('cantidad', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('moneda_sociedad', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('fe_contabilizacion', sa.DateTime(), nullable=True),
        sa.Column('fecha_entrada', sa.DateTime(), nullable=True),
        sa.Column('fecha_valor', sa.DateTime(), nullable=True),
        sa.Column('documento_comercial', sa.BigInteger(), nullable=True),
        sa.Column('hora_entrada', sa.String(length=20), nullable=True),
        sa.Column('moneda_transaccion', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('clave_moneda_transaccion', sa.String(length=10), nullable=True),
        sa.Column('moneda_fuerte', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('clave_moneda_fuerte', sa.String(length=10), nullable=True),
        sa.Column('numero_doc_referencia', sa.BigInteger(), nullable=True),
        sa.Column('numero_documento_2', sa.BigInteger(), nullable=True),
        sa.Column('incoterms', sa.String(length=20), nullable=True),
        sa.Column('incoterms_parte_2', sa.String(length=100), nullable=True),
        sa.Column('clase_documento', sa.String(length=20), nullable=True),
        sa.Column('cond_pago', sa.String(length=20), nullable=True),
        sa.Column('dias_1', sa.Integer(), nullable=True),
        sa.Column('numero_transporte', sa.BigInteger(), nullable=True),
        sa.Column('e', sa.String(length=10), nullable=True),
        sa.Column('tipo_embalaje', sa.String(length=50), nullable=True),
        sa.Column('nombre_producto', sa.String(length=250), nullable=True),
        sa.Column('volumen_toneladas', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('nombre_pagador', sa.String(length=500), nullable=True),
        sa.Column('nombre_solicitante', sa.String(length=500), nullable=True),
        sa.Column('vendedor_sap', sa.String(length=150), nullable=True),
        sa.Column('vendedor', sa.String(length=150), nullable=True),
        sa.Column('vendedor_ok', sa.String(length=150), nullable=True),
        sa.Column('gerencia', sa.String(length=150), nullable=True),
        sa.Column('equipo', sa.String(length=150), nullable=True),
        sa.Column('canal', sa.String(length=100), nullable=True),
        sa.Column('sub_canal', sa.String(length=100), nullable=True),
        sa.Column('dia', sa.Integer(), nullable=True),
        sa.Column('mes', sa.Integer(), nullable=True),
        sa.Column('anio', sa.Integer(), nullable=True),
        sa.Column('tipo_venta', sa.String(length=50), nullable=True),
        sa.Column('localidad', sa.String(length=200), nullable=True),
        sa.Column('provincia', sa.String(length=200), nullable=True),
        sa.Column('dpto', sa.String(length=100), nullable=True),
        sa.Column('region_m', sa.String(length=100), nullable=True),
        sa.Column('ingreso_bruto', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('dpto_pagador', sa.String(length=100), nullable=True),
        sa.Column('localidad_pagador', sa.String(length=200), nullable=True),
        sa.Column('codigo_cliente', sa.BigInteger(), nullable=True),
        sa.Column('bonificaciones', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('centro_distribucion', sa.String(length=100), nullable=True),
        sa.Column('zona_entrega', sa.String(length=100), nullable=True),
        sa.Column('nombre_destinatario', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_hist_ventas_bi_anio_mes', 'hist_ventas_bi', ['anio', 'mes'], unique=False)
    op.create_index('ix_hist_ventas_bi_fe_contabilizacion', 'hist_ventas_bi', ['fe_contabilizacion'], unique=False)
    op.create_index('ix_hist_ventas_bi_doc_ejercicio', 'hist_ventas_bi', ['documento_comercial', 'ejercicio'], unique=False)

    op.create_table(
        'hist_despacho_bi',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('centro_origen', sa.String(length=20), nullable=True),
        sa.Column('ds_centro_origen', sa.String(length=200), nullable=True),
        sa.Column('cod_material', sa.BigInteger(), nullable=True),
        sa.Column('material', sa.String(length=200), nullable=True),
        sa.Column('fecha_salida', sa.DateTime(), nullable=True),
        sa.Column('nro_pedido', sa.BigInteger(), nullable=True),
        sa.Column('cod_destinatario', sa.BigInteger(), nullable=True),
        sa.Column('nom_destinatario', sa.String(length=200), nullable=True),
        sa.Column('poblacion', sa.String(length=100), nullable=True),
        sa.Column('incoterm', sa.String(length=20), nullable=True),
        sa.Column('clase_doc_ventas', sa.String(length=50), nullable=True),
        sa.Column('centro_destino', sa.String(length=20), nullable=True),
        sa.Column('ds_centro_destino', sa.String(length=200), nullable=True),
        sa.Column('atributo_7', sa.String(length=50), nullable=True),
        sa.Column('departamento_facturacion', sa.String(length=100), nullable=True),
        sa.Column('clase_expedicion', sa.String(length=50), nullable=True),
        sa.Column('vc_embalaje', sa.String(length=20), nullable=True),
        sa.Column('cod_transportista', sa.BigInteger(), nullable=True),
        sa.Column('transportista', sa.String(length=200), nullable=True),
        sa.Column('nombre_transportista', sa.String(length=200), nullable=True),
        sa.Column('telefono_1', sa.String(length=50), nullable=True),
        sa.Column('tipo_servicio_transporte', sa.String(length=100), nullable=True),
        sa.Column('placa', sa.String(length=50), nullable=True),
        sa.Column('tipo_vehiculo', sa.String(length=100), nullable=True),
        sa.Column('cod_ruta', sa.String(length=50), nullable=True),
        sa.Column('nom_ruta', sa.String(length=200), nullable=True),
        sa.Column('distancia_km', sa.String(length=50), nullable=True),
        sa.Column('numero_transporte', sa.BigInteger(), nullable=True),
        sa.Column('distancia', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('cantidad', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('despacho_t', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('departamento', sa.String(length=100), nullable=True),
        sa.Column('traslados_t', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('mes', sa.Integer(), nullable=True),
        sa.Column('anio', sa.Integer(), nullable=True),
        sa.Column('grupo_producto', sa.String(length=100), nullable=True),
        sa.Column('tipo_traslado', sa.String(length=100), nullable=True),
        sa.Column('producto', sa.String(length=200), nullable=True),
        sa.Column('centro_distribucion', sa.String(length=100), nullable=True),
        sa.Column('link', sa.String(length=200), nullable=True),
        sa.Column('provincia', sa.String(length=100), nullable=True),
        sa.Column('semana_anio', sa.Integer(), nullable=True),
        sa.Column('traslados', sa.BigInteger(), nullable=True),
        sa.Column('zona_descarga', sa.String(length=100), nullable=True),
        sa.Column('cd', sa.String(length=20), nullable=True),
        sa.Column('localidad', sa.String(length=100), nullable=True),
        sa.Column('tipo_venta', sa.String(length=50), nullable=True),
        sa.Column('vendedor', sa.String(length=150), nullable=True),
        sa.Column('desarrollador', sa.String(length=150), nullable=True),
        sa.Column('codigo_cliente', sa.BigInteger(), nullable=True),
        sa.Column('nombre_cliente', sa.String(length=500), nullable=True),
        sa.Column('equipo', sa.String(length=150), nullable=True),
        sa.Column('localidad_im', sa.String(length=150), nullable=True),
        sa.Column('incoterms_im', sa.String(length=100), nullable=True),
        sa.Column('gerencia', sa.String(length=150), nullable=True),
        sa.Column('semana', sa.String(length=50), nullable=True),
        sa.Column('dia', sa.Integer(), nullable=True),
        sa.Column('canal', sa.String(length=100), nullable=True),
        sa.Column('cod_pagador', sa.BigInteger(), nullable=True),
        sa.Column('pagador', sa.String(length=200), nullable=True),
        sa.Column('precio_pedido', sa.Numeric(precision=18, scale=4), nullable=True),
        sa.Column('unidad_entrega', sa.String(length=20), nullable=True),
        sa.Column('fecha_facturacion', sa.DateTime(), nullable=True),
        sa.Column('nro_factura', sa.BigInteger(), nullable=True),
        sa.Column('tipo_pos_pedido', sa.String(length=50), nullable=True),
        sa.Column('documento_referencia', sa.String(length=50), nullable=True),
        sa.Column('codigo_ferretero', sa.String(length=50), nullable=True),
        sa.Column('rt', sa.String(length=50), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_hist_despacho_bi_anio_mes', 'hist_despacho_bi', ['anio', 'mes'], unique=False)
    op.create_index('ix_hist_despacho_bi_pedido', 'hist_despacho_bi', ['nro_pedido'], unique=False)
    op.create_index('ix_hist_despacho_bi_cliente', 'hist_despacho_bi', ['codigo_cliente'], unique=False)
    op.create_index('ix_hist_despacho_bi_fecha', 'hist_despacho_bi', ['dia'], unique=False)

    op.create_table(
        'etl_period_control',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('anio', sa.Integer(), nullable=False),
        sa.Column('mes', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=20), nullable=False),
        sa.Column('is_active_month', sa.Boolean(), nullable=False),
        sa.Column('ventas_rows', sa.Integer(), nullable=False),
        sa.Column('ventas_ton', sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column('ventas_ingreso', sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column('despacho_rows', sa.Integer(), nullable=False),
        sa.Column('despacho_ton', sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column('despacho_traslados_ton', sa.Numeric(precision=18, scale=4), nullable=False),
        sa.Column('last_run_at', sa.DateTime(), nullable=True),
        sa.Column('closed_at', sa.DateTime(), nullable=True),
        sa.Column('notes', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.Column('updated_at', sa.DateTime(), server_default=sa.text('CURRENT_TIMESTAMP'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_etl_period_control_anio_mes', 'etl_period_control', ['anio', 'mes'], unique=True)


def downgrade() -> None:
    op.drop_index('ix_etl_period_control_anio_mes', table_name='etl_period_control')
    op.drop_table('etl_period_control')

    op.drop_index('ix_hist_despacho_bi_fecha', table_name='hist_despacho_bi')
    op.drop_index('ix_hist_despacho_bi_cliente', table_name='hist_despacho_bi')
    op.drop_index('ix_hist_despacho_bi_pedido', table_name='hist_despacho_bi')
    op.drop_index('ix_hist_despacho_bi_anio_mes', table_name='hist_despacho_bi')
    op.drop_table('hist_despacho_bi')

    op.drop_index('ix_hist_ventas_bi_doc_ejercicio', table_name='hist_ventas_bi')
    op.drop_index('ix_hist_ventas_bi_fe_contabilizacion', table_name='hist_ventas_bi')
    op.drop_index('ix_hist_ventas_bi_anio_mes', table_name='hist_ventas_bi')
    op.drop_table('hist_ventas_bi')
