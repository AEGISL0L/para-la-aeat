"""
Admin configuration for the Ledger (B2B Invoicing) module.

Provides management interfaces for:
- Fiscal configuration (certificates, IBAN, numbering series)
- Formula pricing (tarifas)
- Invoice management
- SEPA remittance batches
- Event log (read-only audit trail)
"""
from django.contrib import admin
from django.utils.html import format_html

from .models import (
    ConfiguracionFiscal,
    ConfiguracionPrecios,
    HonorarioFormaFarmaceutica,
    PrecioFormula,
    TarifaFormula,  # Alias for compatibility
    DatosBancariosDispensadora,
    Factura,
    LineaFactura,
    RemesaSEPA,
    OperacionRemesa,
    EnvioAEAT,
    LoteEnvioAEAT,
    RegistroEventoLedger,
)


@admin.register(ConfiguracionFiscal)
class ConfiguracionFiscalAdmin(admin.ModelAdmin):
    """Admin for fiscal configuration per elaboradora."""

    list_display = ('farmacia', 'nif', 'razon_social', 'serie_facturas', 'verifactu_habilitado', 'exento_iva')
    list_filter = ('verifactu_habilitado', 'exento_iva')
    search_fields = ('farmacia__nombre', 'nif', 'razon_social')
    readonly_fields = ('created_at', 'updated_at', 'ultimo_hash')

    fieldsets = (
        ('Farmacia', {
            'fields': ('farmacia',)
        }),
        ('Datos Fiscales', {
            'fields': ('razon_social', 'nif', 'direccion_fiscal', 'codigo_postal', 'localidad', 'provincia')
        }),
        ('IVA', {
            'fields': ('tipo_iva_default', 'exento_iva'),
        }),
        ('VERI*FACTU - Configuración', {
            'fields': ('verifactu_habilitado', 'tipo_certificado'),
            'description': 'Habilita/deshabilita el envío de facturas a AEAT.'
        }),
        ('Certificado Digital', {
            'fields': ('certificado_digital', 'password_certificado'),
            'description': 'Certificado PKCS#12 para firma electrónica de facturas Facturae.'
        }),
        ('PKCS#11 (Tarjeta Inteligente)', {
            'fields': ('pkcs11_module', 'pkcs11_slot', 'pkcs11_key_label'),
            'classes': ('collapse',),
            'description': 'Configuración para DNIe u otras tarjetas inteligentes.'
        }),
        ('Cuenta Bancaria', {
            'fields': ('iban', 'bic', 'identificador_acreedor'),
            'description': 'Datos bancarios para emisión de remesas SEPA.'
        }),
        ('Numeración', {
            'fields': ('serie_facturas', 'siguiente_numero'),
        }),
        ('VERI*FACTU', {
            'fields': ('ultimo_hash',),
            'classes': ('collapse',)
        }),
        ('Metadatos', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )


@admin.register(ConfiguracionPrecios)
class ConfiguracionPreciosAdmin(admin.ModelAdmin):
    """Admin for pricing configuration."""

    list_display = ('farmacia', 'factor_p', 'margen_default', 'iva_default')
    search_fields = ('farmacia__nombre',)
    readonly_fields = ('created_at', 'updated_at')

    fieldsets = (
        ('Farmacia', {
            'fields': ('farmacia',)
        }),
        ('Factor Regional', {
            'fields': ('factor_p',),
            'description': 'Coeficiente base regional para cálculo de honorarios.'
        }),
        ('Costes Hora', {
            'fields': ('coste_hora_farmaceutico', 'coste_hora_tecnico'),
            'classes': ('collapse',),
            'description': 'Para cálculo detallado de honorarios por tiempo.'
        }),
        ('Márgenes y IVA', {
            'fields': ('margen_default', 'iva_default'),
        }),
        ('Recargos y Mínimos', {
            'fields': ('recargo_urgencia', 'importe_minimo'),
        }),
        ('Metadatos', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )


@admin.register(HonorarioFormaFarmaceutica)
class HonorarioFormaFarmaceuticaAdmin(admin.ModelAdmin):
    """Admin for honorarios by pharmaceutical form."""

    list_display = ('farmacia', 'forma_farmaceutica', 'unidades_desde', 'unidades_hasta', 'honorario')
    list_filter = ('farmacia', 'forma_farmaceutica')
    search_fields = ('farmacia__nombre',)
    ordering = ('farmacia', 'forma_farmaceutica', 'unidades_desde')


@admin.register(PrecioFormula)
class PrecioFormulaAdmin(admin.ModelAdmin):
    """Admin for formula pricing."""

    list_display = ('descripcion', 'farmacia', 'formula', 'forma_farmaceutica', 'precio_unitario', 'tipo_iva', 'activo')
    list_filter = ('activo', 'farmacia', 'forma_farmaceutica', 'tipo_precio', 'dificultad')
    search_fields = ('descripcion', 'codigo', 'farmacia__nombre')
    readonly_fields = ('created_at', 'updated_at', 'coste_total', 'precio_con_iva')

    fieldsets = (
        ('Identificación', {
            'fields': ('farmacia', 'formula', 'codigo', 'descripcion', 'forma_farmaceutica', 'activo')
        }),
        ('Tipo de Precio', {
            'fields': ('tipo_precio', 'precio_unitario', 'tipo_iva'),
            'description': 'Precio fijo o calculado por componentes.'
        }),
        ('Desglose de Costes', {
            'fields': (
                'coste_materias_primas', 'coste_acondicionamiento',
                'honorarios_elaboracion', 'otros_costes', 'margen_aplicado'
            ),
            'classes': ('collapse',),
            'description': 'Detalle de costes para precio calculado o referencia.'
        }),
        ('Elaboración', {
            'fields': ('tiempo_elaboracion_minutos', 'dificultad'),
            'classes': ('collapse',),
        }),
        ('Descuentos por Volumen', {
            'fields': ('descuento_desde_unidades', 'descuento_porcentaje'),
            'classes': ('collapse',),
        }),
        ('Notas', {
            'fields': ('notas',),
            'classes': ('collapse',),
        }),
        ('Calculados', {
            'fields': ('coste_total', 'precio_con_iva'),
            'classes': ('collapse',),
        }),
        ('Metadatos', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )


@admin.register(DatosBancariosDispensadora)
class DatosBancariosDispensadoraAdmin(admin.ModelAdmin):
    """Admin for dispensadora banking details."""

    list_display = ('farmacia', 'iban_display', 'referencia_mandato', 'tipo_mandato', 'activo')
    list_filter = ('activo', 'tipo_mandato')
    search_fields = ('farmacia__nombre', 'iban', 'referencia_mandato')
    readonly_fields = ('created_at', 'updated_at')

    def iban_display(self, obj):
        """Show masked IBAN for security."""
        if obj.iban:
            return f"{obj.iban[:4]}...{obj.iban[-4:]}"
        return "-"
    iban_display.short_description = "IBAN"


class LineaFacturaInline(admin.TabularInline):
    """Inline for invoice lines."""
    model = LineaFactura
    extra = 0
    readonly_fields = ('solicitud', 'descripcion', 'cantidad', 'precio_unitario', 'tipo_iva', 'total_linea')
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Factura)
class FacturaAdmin(admin.ModelAdmin):
    """Admin for invoices."""

    list_display = ('numero_completo', 'elaboradora', 'dispensadora', 'estado', 'total_factura', 'fecha_emision')
    list_filter = ('estado', 'fecha_emision', 'elaboradora')
    search_fields = ('serie', 'numero', 'elaboradora__nombre', 'dispensadora__nombre')
    readonly_fields = (
        'created_at', 'updated_at', 'hash_factura', 'hash_anterior',
        'codigo_qr', 'archivo_xml', 'archivo_pdf'
    )
    date_hierarchy = 'fecha_emision'
    inlines = [LineaFacturaInline]

    fieldsets = (
        ('Identificación', {
            'fields': ('serie', 'numero', 'estado')
        }),
        ('Partes', {
            'fields': ('elaboradora', 'dispensadora')
        }),
        ('Fechas', {
            'fields': ('fecha_emision', 'fecha_vencimiento', 'periodo_desde', 'periodo_hasta'),
        }),
        ('Importes', {
            'fields': ('base_imponible', 'total_iva', 'total_factura'),
        }),
        ('VERI*FACTU', {
            'fields': ('hash_factura', 'hash_anterior', 'codigo_qr', 'enviada_aeat', 'fecha_envio_aeat'),
            'classes': ('collapse',),
            'description': 'Datos de cumplimiento VERI*FACTU (inmutables).'
        }),
        ('Archivos', {
            'fields': ('archivo_xml', 'archivo_pdf'),
            'classes': ('collapse',)
        }),
        ('Observaciones', {
            'fields': ('observaciones',),
            'classes': ('collapse',)
        }),
        ('Metadatos', {
            'fields': ('created_at', 'updated_at', 'created_by'),
            'classes': ('collapse',)
        }),
    )

    def has_delete_permission(self, request, obj=None):
        """Invoices cannot be deleted for audit compliance."""
        return False


class OperacionRemesaInline(admin.TabularInline):
    """Inline for remittance operations."""
    model = OperacionRemesa
    extra = 0
    readonly_fields = ('factura', 'importe', 'cobrada', 'motivo_rechazo')
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(RemesaSEPA)
class RemesaSEPAAdmin(admin.ModelAdmin):
    """Admin for SEPA remittance batches."""

    list_display = ('referencia', 'elaboradora', 'estado', 'num_operaciones', 'importe_total', 'fecha_cobro')
    list_filter = ('estado', 'fecha_cobro', 'elaboradora')
    search_fields = ('referencia', 'elaboradora__nombre')
    readonly_fields = ('created_at', 'updated_at', 'archivo_xml')
    date_hierarchy = 'fecha_cobro'
    inlines = [OperacionRemesaInline]

    fieldsets = (
        ('Identificación', {
            'fields': ('referencia', 'elaboradora', 'estado')
        }),
        ('Importes', {
            'fields': ('num_operaciones', 'importe_total'),
        }),
        ('Fechas', {
            'fields': ('fecha_cobro',),
        }),
        ('Archivo SEPA', {
            'fields': ('archivo_xml',),
            'classes': ('collapse',)
        }),
        ('Observaciones', {
            'fields': ('observaciones',),
            'classes': ('collapse',)
        }),
        ('Metadatos', {
            'fields': ('created_at', 'updated_at', 'created_by'),
            'classes': ('collapse',)
        }),
    )


@admin.register(EnvioAEAT)
class EnvioAEATAdmin(admin.ModelAdmin):
    """Admin for AEAT submission tracking."""

    list_display = (
        'factura', 'tipo_envio', 'estado', 'csv_aeat',
        'entorno', 'intentos', 'enviado_at'
    )
    list_filter = ('estado', 'tipo_envio', 'entorno', 'created_at')
    search_fields = ('factura__serie', 'factura__numero', 'csv_aeat')
    readonly_fields = (
        'factura', 'tipo_envio', 'estado', 'csv_aeat', 'estado_aeat',
        'errores_json', 'respuesta_raw', 'intentos', 'proximo_reintento',
        'entorno', 'created_at', 'updated_at', 'enviado_at', 'enviado_por'
    )
    date_hierarchy = 'created_at'

    fieldsets = (
        ('Factura', {
            'fields': ('factura', 'tipo_envio')
        }),
        ('Estado', {
            'fields': ('estado', 'entorno', 'intentos', 'proximo_reintento')
        }),
        ('Respuesta AEAT', {
            'fields': ('csv_aeat', 'estado_aeat', 'errores_json'),
        }),
        ('Datos Técnicos', {
            'fields': ('respuesta_raw',),
            'classes': ('collapse',)
        }),
        ('Auditoría', {
            'fields': ('created_at', 'updated_at', 'enviado_at', 'enviado_por'),
            'classes': ('collapse',)
        }),
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(LoteEnvioAEAT)
class LoteEnvioAEATAdmin(admin.ModelAdmin):
    """Admin for AEAT batch submission tracking."""

    list_display = (
        'referencia', 'elaboradora', 'estado', 'total_facturas',
        'facturas_correctas', 'facturas_error', 'entorno', 'created_at'
    )
    list_filter = ('estado', 'entorno', 'elaboradora', 'created_at')
    search_fields = ('referencia', 'descripcion', 'elaboradora__nombre')
    readonly_fields = (
        'referencia', 'estado', 'total_facturas', 'facturas_correctas',
        'facturas_error', 'entorno', 'created_at', 'updated_at',
        'completado_at', 'created_by'
    )
    date_hierarchy = 'created_at'

    fieldsets = (
        ('Identificación', {
            'fields': ('referencia', 'elaboradora', 'descripcion')
        }),
        ('Estado', {
            'fields': ('estado', 'entorno')
        }),
        ('Métricas', {
            'fields': ('total_facturas', 'facturas_correctas', 'facturas_error'),
        }),
        ('Auditoría', {
            'fields': ('created_at', 'updated_at', 'completado_at', 'created_by'),
            'classes': ('collapse',)
        }),
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(RegistroEventoLedger)
class RegistroEventoLedgerAdmin(admin.ModelAdmin):
    """Admin for ledger event log (read-only audit trail)."""

    list_display = ('timestamp', 'tipo', 'factura', 'remesa', 'usuario', 'ip_address')
    list_filter = ('tipo', 'timestamp')
    search_fields = ('descripcion', 'usuario__username', 'ip_address')
    readonly_fields = (
        'timestamp', 'tipo', 'factura', 'remesa',
        'usuario', 'ip_address', 'descripcion', 'datos_json', 'hash_evento'
    )
    date_hierarchy = 'timestamp'

    def has_add_permission(self, request):
        """Events are created programmatically, not manually."""
        return False

    def has_change_permission(self, request, obj=None):
        """Events are immutable for audit compliance."""
        return False

    def has_delete_permission(self, request, obj=None):
        """Events cannot be deleted for audit compliance."""
        return False
