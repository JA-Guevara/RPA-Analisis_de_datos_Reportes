from __future__ import annotations

import pandas as pd

# Mapeo oficial para VENTAS BI (77 columnas identicas a BASE PANEL)
VENTAS_BI_MAPPING = {
    "ejercicio": "Ejercicio",
    "sociedad": "Sociedad",
    "organizacion_ventas": "Organización ventas",
    "centro": "Centro",
    "division": "División",
    "oficina_ventas": "Oficina de ventas",
    "canal_distribucion": "Canal distribución",
    "sector": "Sector",
    "numero_cuenta": "Número de cuenta",
    "centro_beneficio": "Centro de beneficio",
    "material": "Material",
    "unidad_medida_base": "Unidad medida base",
    "periodo_contable": "Período contable",
    "clave_pais": "Clave de país",
    "region_sap": "Región SAP",
    "poblacion_sap": "Población SAP",
    "grupo_vendedores": "Grupo de vendedores",
    "pagador": "Pagador/ Responsable de Pago",
    "emisor_solicitante": "Emisor Orden/ Solicitante",
    "customer_bill_to": "Customer number (Bill-to",
    "destinatario": "Destinatario",
    "grupo_clientes_2": "Grupo de clientes 2",
    "atributo_6": "Atributo 6",
    "atributo_7": "Atributo 7",
    "atributo_10": "Atributo 10",
    "clase_factura": "Clase de factura",
    "nombre_usuario": "Nombre del usuario",
    "texto": "Texto",
    "numero_documento": "Nº documento",
    "cantidad": "Cantidad",
    "moneda_sociedad": "Moneda de sociedad",
    "fe_contabilizacion": "Fe.contabilización",
    "fecha_entrada": "Fecha de entrada",
    "fecha_valor": "Fecha valor",
    "documento_comercial": "Documento comercial",
    "hora_entrada": "Hora de entrada",
    "moneda_transaccion": "Moneda transacción",
    "clave_moneda_transaccion": "Clave Moneda transacción",
    "moneda_fuerte": "Moneda fuerte",
    "clave_moneda_fuerte": "Clave Moneda fuerte",
    "numero_doc_referencia": "Nº doc.referencia",
    "numero_documento_2": "Nº documento2",
    "incoterms": "Incoterms",
    "incoterms_parte_2": "Incoterms, parte 2",
    "clase_documento": "Clase de documento",
    "cond_pago": "Cond. Pago",
    "dias_1": "Días 1",
    "numero_transporte": "Nº de transporte",
    "e": "E",
    "tipo_embalaje": "TIPO DE EMBALAJE",
    "nombre_producto": "NOMBRE DE PRODUCTO",
    "volumen_toneladas": "VOLUMEN TONELADAS",
    "nombre_pagador": "NOMBRE PAGADOR",
    "nombre_solicitante": "NOMBRE SOLICITANTE",
    "vendedor_sap": "VENDEDOR SAP",
    "vendedor": "VENDEDOR",
    "vendedor_ok": "VENDEDOR OK",
    "gerencia": "GERENCIA",
    "equipo": "EQUIPO",
    "canal": "CANAL",
    "sub_canal": "SUB CANAL",
    "dia": "DIA",
    "mes": "MES",
    "anio": "AÑO",
    "tipo_venta": "TIPO DE VENTA",
    "localidad": "LOCALIDAD",
    "provincia": "PROVINCIA",
    "dpto": "DPTO",
    "region_m": "REGION M",
    "ingreso_bruto": "INGRESO BRUTO",
    "dpto_pagador": "DPTO PAGADOR",
    "localidad_pagador": "LOCALIDAD PAGADOR",
    "codigo_cliente": "CÓDIGO CLIENTE",
    "bonificaciones": "Bonificaciones",
    "centro_distribucion": "CENTRO DE DISTRIBUCIÓN",
    "zona_entrega": "ZONA DE ENTREGA",
    "nombre_destinatario": "NOMBRE DESTINATARIO",
}

# 3 columnas técnicas/internas de BASE PANEL que no existen en el contrato de Power BI (74 cols)
VENTAS_BI_EXPORT_EXCLUDED_FIELDS: frozenset[str] = frozenset({
    "numero_transporte",
    "localidad_pagador",
    "codigo_cliente",
})

# Mapeo oficial de salida para Power BI y VENTAS.xlsx (74 columnas exactas alineadas a HISTORIAL VENTAS [VENTAS])
VENTAS_BI_EXPORT_MAPPING: dict[str, str] = {
    k: v for k, v in VENTAS_BI_MAPPING.items() if k not in VENTAS_BI_EXPORT_EXCLUDED_FIELDS
}

# Mapeo oficial para DESPACHO MES (20 columnas alineadas al Libro1 Oficial)
DESPACHO_MES_MAPPING = {
    "gerencia": "GERENCIA",
    "equipo": "EQUIPO",
    "departamento": "Departamento",
    "localidad": "Localidad",
    "centro_distribucion": "Centro de Distribución",
    "producto": "Producto",
    "incoterms": "Incoterms",
    "fecha": "Fecha",
    "mes": "Mes",
    "dia": "Día",
    "codigo_cliente": "CODIGO CLIENTE",
    "rf": "RF",
    "despacho_t": "Despacho(t)",
    "rf_ajustado_im": "RF AJUSTADO _ IM",
    "proyeccion": "PROYECCIÓN",
    "nombre_cliente": "NOMBRE CLIENTE",
    "vendedor": "VENDEDOR",
    "tipo_venta": "TIPO DE VENTA",
    "canal": "CANAL",
    "semana2": "SEMANA2",
}

# Mapeo oficial para DESPACHO BI (79 columnas exactas alineadas 1-a-1 a BasePanel DESPACHOS BI)
DESPACHO_BI_MAPPING = {
    "centro_origen": "Centro Proveedor",
    "ds_centro_origen": "Ds Centro Proveedor",
    "cod_material": "Material",
    "material": "Ds Material",
    "fecha_salida": "Día natural",
    "nro_pedido": "Documento venta",
    "cod_destinatario": "Cod. Destinatario mcía.",
    "nom_destinatario": "Destinatario mcía.",
    "poblacion": "Población",
    "incoterm": "Incoterms",
    "clase_doc_ventas": "Clase doc.ventas",
    "centro_destino": "Cod. Centro Receptor",
    "ds_centro_destino": "Ds Centro Receptor",
    "atributo_7": "Atributo 7",
    "departamento_facturacion": "Departamento Facturación",
    "clase_expedicion": "Clase de expedición",
    "vc_embalaje": "VC - Embalaje",
    "cod_transportista": "Cod.Transportista",
    "transportista": "Transportista",
    "nombre_transportista": "Nombre",
    "telefono_1": "Teléfono 1",
    "tipo_servicio_transporte": "Tipo de Servicio Transporte",
    "placa": "Placa",
    "tipo_vehiculo": "Tp. vehiculo",
    "cod_ruta": "Ruta",
    "nom_ruta": "Ds Ruta",
    "distancia_km": "Distancia(KM)",
    "numero_transporte": "Nº transporte",
    "distancia": "Distancia",
    "cantidad": "Cantidad",
    "despacho_t": "Despacho(t)",
    "departamento": "Departamento",
    "traslados_t": "Traslados (t)",
    "mes": "Mes",
    "anio": "Año",
    "grupo_producto": "Grupo de Producto",
    "tipo_traslado": "Tipo de Traslado",
    "producto": "Producto",
    "centro_distribucion": "Centro de Distribución",
    "link": "LINK",
    "provincia": "Provincia",
    "semana_anio": "Semana Año",
    "traslados": "Traslados",
    "zona_descarga": "Zona de descarga",
    "cd": "CD",
    "localidad": "Localidad",
    "tipo_venta": "Tipo de venta",
    "vendedor": "VENDEDOR",
    "desarrollador": "DESARROLLADOR",
    "codigo_cliente": "CODIGO CLIENTE",
    "equipo": "EQUIPO",
    "localidad_im": "LOCALIDAD IM",
    "incoterms_im": "INCOTERMS IM",
    "gerencia": "GERENCIA",
    "semana": "Semana",
    "dia": "x",
    "xx": "XX",
    "columna1": "Columna1",
    "columna2": "Columna2",
    "columna3": "Columna3",
    "columna4": "Columna4",
    "columna5": "Columna5",
    "columna6": "Columna6",
    "columna7": "Columna7",
    "columna8": "Columna8",
    "columna9": "Columna9",
    "columna10": "Columna10",
    "columna11": "Columna11",
    "columna12": "Columna12",
    "cod_pagador": "Cod. Pagador mcía.",
    "pagador": "Pagador mcía.",
    "precio_pedido": "Precio pedido",
    "unidad_entrega": "Unid. Venta",
    "fecha_facturacion": "Fecha facturación",
    "nro_factura": "Nro de factura",
    "tipo_pos_pedido": "Tipo pos. ped.",
    "documento_referencia": "Documento Referencia",
    "codigo_ferretero": "Código Ferretero",
    "rt": "RT",
}


def _normalize_col_header(text: str) -> str:
    import unicodedata

    raw = str(text or "").replace("Nº", "NO").replace("N°", "NO")
    nfkd = unicodedata.normalize("NFKD", raw)
    ascii_text = "".join(c for c in nfkd if not unicodedata.combining(c))
    return " ".join(ascii_text.upper().split())


def map_export_columns(df: pd.DataFrame, mapping: dict[str, str]) -> pd.DataFrame:
    # Renombra y reordena columnas para exportacion sin tocar nombres internos de BD
    renamed = df.rename(columns=mapping)
    ordered_cols = [target for target in mapping.values() if target in renamed.columns]
    remaining = [c for c in renamed.columns if c not in ordered_cols]
    return renamed[ordered_cols + remaining]


def map_import_columns(df: pd.DataFrame, mapping: dict[str, str], allowed_fields: set[str] | tuple[str, ...] | None = None) -> pd.DataFrame:
    # Invierte el mapeo de negocio -> nombres internos de BD tolerando acentos y simbolos
    inverse_exact: dict[str, str] = {v: k for k, v in mapping.items()}
    inverse_norm: dict[str, str] = {_normalize_col_header(v): k for k, v in mapping.items()}

    rename_dict: dict[str, str] = {}
    used_targets: set[str] = set()
    for col in df.columns:
        col_str = str(col).strip()
        target = inverse_exact.get(col_str) or inverse_norm.get(_normalize_col_header(col_str))
        if target and target not in used_targets:
            if allowed_fields is None or target in allowed_fields:
                rename_dict[col] = target
                used_targets.add(target)

    out = df.rename(columns=rename_dict)
    keep = list(dict.fromkeys(rename_dict.values()))
    return out[keep].copy() if keep else pd.DataFrame()
