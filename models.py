"""
Modelos del módulo LEDGER (Facturación B2B).

Este módulo gestiona:
- Configuración fiscal de elaboradoras
- Tarifas de fórmulas
- Datos bancarios y mandatos SEPA de dispensadoras
- Facturas y líneas de factura
- Remesas SEPA para cobros

Cumplimiento normativo:
- Ley 18/2022 (Crea y Crece) - Factura electrónica B2B
- VERI*FACTU (Ley Antifraude) - Sistema verificación AEAT
- Facturae 3.2.2 - Formato XML oficial España
- SEPA ISO 20022 - Remesas bancarias (pain.008)

IMPORTANTE: Este módulo está desactivado por defecto.
Activar en Admin > Configuración del sitio > enable_ledger
"""
from django.db import models
from django.conf import settings
from django.core.signing import Signer, BadSignature
from django.core.validators import MinValueValidator, MaxValueValidator, FileExtensionValidator
from decimal import Decimal


def validate_file_size(value, max_size_mb=5):
    """Validate file size doesn't exceed max_size_mb."""
    if value.size > max_size_mb * 1024 * 1024:
        from django.core.exceptions import ValidationError
        raise ValidationError(f'El archivo no puede superar {max_size_mb}MB.')


def certificate_file_validator(value):
    """Validate certificate file size."""
    validate_file_size(value, max_size_mb=2)


def mandate_file_validator(value):
    """Validate mandate document file size."""
    validate_file_size(value, max_size_mb=10)


class ConfiguracionFiscal(models.Model):
    """
    Configuración fiscal de la farmacia elaboradora.

    Incluye datos fiscales, series de facturación, configuración IVA,
    certificado digital para firma electrónica y datos bancarios para cobros.
    """
    farmacia = models.OneToOneField(
        'solicitudes.FarmaciaElaboradora',
        on_delete=models.CASCADE,
        related_name='configuracion_fiscal'
    )

    # Datos fiscales
    razon_social = models.CharField(max_length=200, verbose_name='Razón social')
    nif = models.CharField(max_length=15, verbose_name='NIF/CIF')
    direccion_fiscal = models.TextField(verbose_name='Dirección fiscal')
    codigo_postal = models.CharField(max_length=10, blank=True)
    localidad = models.CharField(max_length=100, blank=True)
    provincia = models.CharField(max_length=100, blank=True)

    # Series de facturación
    serie_facturas = models.CharField(
        max_length=10,
        default='F',
        verbose_name='Serie de facturas',
        help_text='Prefijo para numeración (ej: F, FACT, 2026)'
    )
    siguiente_numero = models.PositiveIntegerField(
        default=1,
        verbose_name='Siguiente número de factura'
    )

    # Configuración IVA
    tipo_iva_default = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('4.00'),
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        verbose_name='Tipo IVA por defecto (%)'
    )
    exento_iva = models.BooleanField(
        default=False,
        verbose_name='Exento de IVA',
        help_text='Marcar solo en casos especiales de exención. Las fórmulas magistrales normalmente tributan al 4%'
    )

    # VERI*FACTU mode
    verifactu_habilitado = models.BooleanField(
        default=True,
        verbose_name='VERI*FACTU habilitado',
        help_text='Si está deshabilitado, las facturas no se envían a AEAT y muestran "Factura no verificable"'
    )

    # VERI*FACTU - Certificate configuration
    class TipoCertificado(models.TextChoices):
        ARCHIVO = 'archivo', 'Archivo .p12/.pfx'
        PKCS11 = 'pkcs11', 'Tarjeta inteligente (DNIe/PKCS#11)'

    tipo_certificado = models.CharField(
        max_length=10,
        choices=TipoCertificado.choices,
        default=TipoCertificado.ARCHIVO,
        verbose_name='Tipo de certificado',
        help_text='Archivo .p12 o tarjeta inteligente (DNIe)'
    )

    # Option 1: Certificate file (.p12/.pfx)
    certificado_digital = models.FileField(
        upload_to='certificados/',
        null=True,
        blank=True,
        verbose_name='Certificado digital (.p12/.pfx)',
        help_text='Certificado digital cualificado para firma electrónica',
        validators=[
            FileExtensionValidator(allowed_extensions=['p12', 'pfx']),
            certificate_file_validator,
        ]
    )
    _password_certificado = models.CharField(
        max_length=255,
        blank=True,
        db_column='password_certificado',
        verbose_name='Contraseña del certificado (cifrada)',
        help_text='Almacenada con firma criptográfica'
    )

    # Option 2: PKCS#11 (Smart card / DNIe)
    pkcs11_module = models.CharField(
        max_length=500,
        blank=True,
        default='/usr/lib64/opensc-pkcs11.so',
        verbose_name='Módulo PKCS#11',
        help_text='Ruta al módulo PKCS#11 (ej: /usr/lib64/opensc-pkcs11.so)'
    )
    pkcs11_slot = models.PositiveIntegerField(
        default=0,
        verbose_name='Slot PKCS#11',
        help_text='Número de slot del lector de tarjetas (normalmente 0)'
    )
    pkcs11_key_label = models.CharField(
        max_length=100,
        blank=True,
        verbose_name='Etiqueta de clave PKCS#11',
        help_text='Etiqueta de la clave privada en la tarjeta (opcional)'
    )

    @property
    def password_certificado(self):
        """Decrypt and return the certificate password."""
        if not self._password_certificado:
            return ''
        try:
            signer = Signer()
            return signer.unsign(self._password_certificado)
        except BadSignature:
            # If signature is invalid, return empty (corrupted data)
            return ''

    @password_certificado.setter
    def password_certificado(self, value):
        """Encrypt and store the certificate password."""
        if value:
            signer = Signer()
            self._password_certificado = signer.sign(value)
        else:
            self._password_certificado = ''
    ultimo_hash = models.CharField(
        max_length=64,
        blank=True,
        verbose_name='Último hash VERI*FACTU',
        help_text='Hash SHA-256 de la última factura (para encadenamiento)'
    )

    # Datos bancarios (para cobros SEPA)
    iban = models.CharField(max_length=34, blank=True, verbose_name='IBAN')
    bic = models.CharField(max_length=11, blank=True, verbose_name='BIC/SWIFT')
    identificador_acreedor = models.CharField(
        max_length=35,
        blank=True,
        verbose_name='Identificador de acreedor SEPA',
        help_text='Creditor Identifier para adeudos directos SEPA'
    )

    # Auditoría
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Configuración fiscal'
        verbose_name_plural = 'Configuraciones fiscales'

    def __str__(self):
        return f"Config. fiscal: {self.farmacia.nombre}"

    def obtener_siguiente_numero(self):
        """Obtiene y reserva el siguiente número de factura."""
        numero = self.siguiente_numero
        self.siguiente_numero += 1
        self.save(update_fields=['siguiente_numero'])
        return numero


class FormaFarmaceutica(models.TextChoices):
    """Formas farmacéuticas para fórmulas magistrales."""
    CAPSULAS = 'capsulas', 'Cápsulas'
    COMPRIMIDOS = 'comprimidos', 'Comprimidos'
    POMADA = 'pomada', 'Pomada/Crema/Ungüento'
    GEL = 'gel', 'Gel'
    SOLUCION = 'solucion', 'Solución'
    JARABE = 'jarabe', 'Jarabe'
    SUSPENSION = 'suspension', 'Suspensión'
    EMULSION = 'emulsion', 'Emulsión'
    SUPOSITORIO = 'supositorio', 'Supositorios'
    OVULO = 'ovulo', 'Óvulos'
    POLVO = 'polvo', 'Papelillos/Polvos'
    GOTAS = 'gotas', 'Gotas'
    COLIRIO = 'colirio', 'Colirio'
    INYECTABLE = 'inyectable', 'Inyectable estéril'
    AEROSOL = 'aerosol', 'Aerosol/Inhalador'
    PARCHE = 'parche', 'Parche transdérmico'
    OTRA = 'otra', 'Otra'


class ConfiguracionPrecios(models.Model):
    """
    Configuración general de precios de la elaboradora.

    Define parámetros base para el cálculo de precios:
    - Factor P regional
    - Costes hora de personal
    - Márgenes por defecto
    - Recargos
    """
    farmacia = models.OneToOneField(
        'solicitudes.FarmaciaElaboradora',
        on_delete=models.CASCADE,
        related_name='configuracion_precios'
    )

    # Factor P regional (coeficiente base)
    factor_p = models.DecimalField(
        max_digits=6,
        decimal_places=4,
        default=Decimal('1.0000'),
        verbose_name='Factor P',
        help_text='Coeficiente regional para cálculo de honorarios'
    )

    # Costes hora personal (opcional, para cálculo detallado)
    coste_hora_farmaceutico = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Coste hora farmacéutico (€)',
        help_text='Para cálculo detallado de honorarios'
    )
    coste_hora_tecnico = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Coste hora técnico (€)',
        help_text='Para cálculo detallado de honorarios'
    )

    # Márgenes por defecto
    margen_default = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('30.00'),
        verbose_name='Margen por defecto (%)',
        help_text='Margen sobre coste para precios calculados'
    )

    # IVA por defecto (4% superreducido para medicamentos)
    iva_default = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('4.00'),
        verbose_name='IVA por defecto (%)',
        help_text='4% superreducido para fórmulas magistrales'
    )

    # Recargos
    recargo_urgencia = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('25.00'),
        verbose_name='Recargo urgencia (%)'
    )

    # Pedido mínimo
    importe_minimo = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Importe mínimo pedido (€)'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Configuración de precios'
        verbose_name_plural = 'Configuraciones de precios'

    def __str__(self):
        return f"Config precios: {self.farmacia.nombre}"


class HonorarioFormaFarmaceutica(models.Model):
    """
    Tabla de honorarios por forma farmacéutica.

    Define los honorarios de elaboración según:
    - Forma farmacéutica (cápsulas, pomadas, etc.)
    - Rango de unidades elaboradas
    """
    farmacia = models.ForeignKey(
        'solicitudes.FarmaciaElaboradora',
        on_delete=models.CASCADE,
        related_name='honorarios_forma'
    )
    forma_farmaceutica = models.CharField(
        max_length=20,
        choices=FormaFarmaceutica.choices,
        verbose_name='Forma farmacéutica'
    )

    # Rango de unidades
    unidades_desde = models.PositiveIntegerField(
        default=1,
        verbose_name='Desde (unidades)'
    )
    unidades_hasta = models.PositiveIntegerField(
        default=10,
        verbose_name='Hasta (unidades)'
    )

    # Honorario para este rango
    honorario = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(0)],
        verbose_name='Honorario (€)'
    )

    # Tiempo estimado (referencia)
    tiempo_minutos = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name='Tiempo estimado (min)',
        help_text='Tiempo de elaboración estimado'
    )

    class Meta:
        verbose_name = 'Honorario por forma farmacéutica'
        verbose_name_plural = 'Honorarios por forma farmacéutica'
        ordering = ['forma_farmaceutica', 'unidades_desde']
        unique_together = ['farmacia', 'forma_farmaceutica', 'unidades_desde']

    def __str__(self):
        return f"{self.get_forma_farmaceutica_display()} ({self.unidades_desde}-{self.unidades_hasta}): {self.honorario}€"


class PrecioFormula(models.Model):
    """
    Precio de una fórmula magistral.

    Puede ser:
    - Precio fijo: se establece manualmente
    - Precio calculado: suma de componentes (materias primas + acondicionamiento + honorarios + margen)

    Si formula=None, es un precio genérico que aplica a fórmulas sin precio específico.
    """
    farmacia = models.ForeignKey(
        'solicitudes.FarmaciaElaboradora',
        on_delete=models.CASCADE,
        related_name='precios_formulas'
    )
    formula = models.ForeignKey(
        'solicitudes.Formula',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='precios',
        help_text='Vacío = precio genérico para fórmulas sin precio específico'
    )

    # Identificación
    codigo = models.CharField(
        max_length=20,
        blank=True,
        verbose_name='Código interno'
    )
    descripcion = models.CharField(
        max_length=200,
        verbose_name='Descripción'
    )
    forma_farmaceutica = models.CharField(
        max_length=20,
        choices=FormaFarmaceutica.choices,
        default=FormaFarmaceutica.OTRA,
        verbose_name='Forma farmacéutica'
    )

    # Tipo de precio
    class TipoPrecio(models.TextChoices):
        FIJO = 'fijo', 'Precio fijo'
        CALCULADO = 'calculado', 'Calculado por componentes'

    tipo_precio = models.CharField(
        max_length=10,
        choices=TipoPrecio.choices,
        default=TipoPrecio.FIJO,
        verbose_name='Tipo de precio'
    )

    # Precio final (si tipo=fijo, o resultado del cálculo)
    precio_unitario = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(0)],
        verbose_name='Precio unitario (€)',
        help_text='Precio base sin IVA'
    )

    # === Desglose de costes (para tipo=calculado o referencia) ===
    coste_materias_primas = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Coste materias primas (€)',
        help_text='Principios activos + excipientes'
    )
    coste_acondicionamiento = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Coste acondicionamiento (€)',
        help_text='Envase + cierre + etiquetado'
    )
    honorarios_elaboracion = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Honorarios elaboración (€)'
    )
    otros_costes = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Otros costes (€)',
        help_text='Controles, documentación, etc.'
    )
    margen_aplicado = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name='Margen aplicado (%)'
    )

    # Tiempo de elaboración
    tiempo_elaboracion_minutos = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name='Tiempo elaboración (min)'
    )

    # Dificultad técnica
    class Dificultad(models.TextChoices):
        BAJA = 'baja', 'Baja'
        MEDIA = 'media', 'Media'
        ALTA = 'alta', 'Alta'
        MUY_ALTA = 'muy_alta', 'Muy alta'

    dificultad = models.CharField(
        max_length=10,
        choices=Dificultad.choices,
        default=Dificultad.MEDIA,
        verbose_name='Dificultad técnica'
    )

    # IVA
    tipo_iva = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('4.00'),
        verbose_name='Tipo IVA (%)',
        help_text='4% superreducido para medicamentos'
    )

    # Descuentos por volumen
    descuento_desde_unidades = models.PositiveIntegerField(
        default=0,
        verbose_name='Descuento desde (unidades)',
        help_text='0 = sin descuento por volumen'
    )
    descuento_porcentaje = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('0.00'),
        verbose_name='Descuento (%)'
    )

    # Notas
    notas = models.TextField(
        blank=True,
        verbose_name='Notas',
        help_text='Observaciones sobre el precio'
    )

    # Estado
    activo = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Precio de fórmula'
        verbose_name_plural = 'Precios de fórmulas'
        unique_together = ['farmacia', 'formula']
        ordering = ['descripcion']

    def __str__(self):
        return f"{self.descripcion}: {self.precio_unitario}€"

    @property
    def coste_total(self):
        """Suma de todos los costes antes del margen."""
        return (
            (self.coste_materias_primas or Decimal('0')) +
            (self.coste_acondicionamiento or Decimal('0')) +
            (self.honorarios_elaboracion or Decimal('0')) +
            (self.otros_costes or Decimal('0'))
        )

    @property
    def precio_con_iva(self):
        """Precio unitario con IVA incluido."""
        return self.precio_unitario * (1 + self.tipo_iva / 100)

    def calcular_precio(self):
        """
        Calcula el precio unitario basado en los costes + margen.
        Solo aplica si tipo_precio='calculado'.
        """
        if self.tipo_precio != self.TipoPrecio.CALCULADO:
            return self.precio_unitario

        coste = self.coste_total
        margen = self.margen_aplicado or Decimal('0')
        return coste * (1 + margen / 100)

    def save(self, *args, **kwargs):
        """Auto-calcula precio si es tipo calculado."""
        if self.tipo_precio == self.TipoPrecio.CALCULADO:
            self.precio_unitario = self.calcular_precio()
        super().save(*args, **kwargs)


# Alias para compatibilidad con código existente
TarifaFormula = PrecioFormula


class DatosBancariosDispensadora(models.Model):
    """Datos bancarios y mandato SEPA de dispensadoras."""
    farmacia = models.OneToOneField(
        'solicitudes.FarmaciaDispensadora',
        on_delete=models.CASCADE,
        related_name='datos_bancarios'
    )
    iban = models.CharField(max_length=34, verbose_name='IBAN')
    bic = models.CharField(max_length=11, blank=True, verbose_name='BIC/SWIFT')
    titular_cuenta = models.CharField(max_length=200, verbose_name='Titular de la cuenta')
    referencia_mandato = models.CharField(max_length=35, unique=True, verbose_name='Referencia mandato')
    fecha_firma_mandato = models.DateField(verbose_name='Fecha firma mandato')

    class TipoMandato(models.TextChoices):
        CORE = 'CORE', 'SEPA Core'
        B2B = 'B2B', 'SEPA B2B'

    tipo_mandato = models.CharField(
        max_length=10,
        choices=TipoMandato.choices,
        default=TipoMandato.B2B
    )
    documento_mandato = models.FileField(
        upload_to='mandatos/',
        null=True,
        blank=True,
        verbose_name='Documento del mandato',
        help_text='PDF o imagen escaneada del mandato firmado',
        validators=[
            FileExtensionValidator(allowed_extensions=['pdf', 'jpg', 'jpeg', 'png']),
            mandate_file_validator,
        ]
    )
    activo = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Datos bancarios dispensadora'
        verbose_name_plural = 'Datos bancarios dispensadoras'

    def __str__(self):
        return f"SEPA {self.farmacia.nombre}: ***{self.iban[-4:]}"


class Factura(models.Model):
    """Factura emitida por elaboradora a dispensadora."""

    class Estado(models.TextChoices):
        BORRADOR = 'borrador', 'Borrador'
        EMITIDA = 'emitida', 'Emitida'
        ENVIADA = 'enviada', 'Enviada'
        COBRADA = 'cobrada', 'Cobrada'
        ANULADA = 'anulada', 'Anulada'

    elaboradora = models.ForeignKey(
        'solicitudes.FarmaciaElaboradora',
        on_delete=models.PROTECT,
        related_name='facturas_emitidas'
    )
    dispensadora = models.ForeignKey(
        'solicitudes.FarmaciaDispensadora',
        on_delete=models.PROTECT,
        related_name='facturas_recibidas'
    )

    # Identificación
    serie = models.CharField(max_length=10)
    numero = models.PositiveIntegerField()
    fecha_emision = models.DateField()
    fecha_vencimiento = models.DateField()

    # Periodo facturado
    periodo_desde = models.DateField()
    periodo_hasta = models.DateField()

    # Totales
    base_imponible = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    total_iva = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    total_factura = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))

    # Estado
    estado = models.CharField(max_length=20, choices=Estado.choices, default=Estado.BORRADOR)

    # VERI*FACTU
    hash_factura = models.CharField(max_length=64, blank=True)
    hash_anterior = models.CharField(max_length=64, blank=True)
    enviada_aeat = models.BooleanField(default=False)
    fecha_envio_aeat = models.DateTimeField(null=True, blank=True)
    csv_aeat = models.CharField(
        max_length=50,
        blank=True,
        verbose_name='CSV AEAT',
        help_text='Código Seguro de Verificación de AEAT'
    )
    codigo_qr = models.TextField(blank=True)

    # FAQ 17: Campos para subsanación de registros rechazados
    es_subsanacion = models.BooleanField(
        default=False,
        verbose_name='Es subsanación',
        help_text='Indica si este registro de facturación subsana otro previamente generado'
    )
    rechazo_previo = models.BooleanField(
        default=False,
        verbose_name='Rechazo previo',
        help_text='Solo si es_subsanacion=True: indica si el registro original fue rechazado por AEAT'
    )

    # Archivos
    archivo_pdf = models.FileField(upload_to='facturas/pdf/%Y/%m/', null=True, blank=True)
    archivo_xml = models.FileField(upload_to='facturas/xml/%Y/%m/', null=True, blank=True)

    observaciones = models.TextField(blank=True)

    # Auditoría
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='facturas_creadas'
    )

    class Meta:
        verbose_name = 'Factura'
        verbose_name_plural = 'Facturas'
        unique_together = ['elaboradora', 'serie', 'numero']
        ordering = ['-fecha_emision', '-numero']

    def __str__(self):
        return f"{self.serie}-{self.numero:06d}"

    @property
    def numero_completo(self):
        return f"{self.serie}-{self.numero:06d}"

    @property
    def tipo_iva(self):
        """Get the primary IVA rate from lines (for AEAT submission)."""
        primera_linea = self.lineas.first()
        if primera_linea:
            return primera_linea.tipo_iva
        return Decimal('21.00')

    @property
    def cuota_iva(self):
        """Alias for total_iva (for AEAT compatibility)."""
        return self.total_iva

    def calcular_totales(self):
        """Recalcula totales desde las líneas."""
        lineas = self.lineas.all()
        self.base_imponible = sum(l.base_imponible for l in lineas)
        self.total_iva = sum(l.cuota_iva for l in lineas)
        self.total_factura = sum(l.total_linea for l in lineas)
        return self


class LineaFactura(models.Model):
    """Línea de detalle de factura."""
    factura = models.ForeignKey(Factura, on_delete=models.CASCADE, related_name='lineas')
    solicitud = models.ForeignKey(
        'solicitudes.SolicitudFormula',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='lineas_factura'
    )
    descripcion = models.CharField(max_length=500)
    cantidad = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('1.00'))
    precio_unitario = models.DecimalField(max_digits=10, decimal_places=2)
    descuento = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'))
    tipo_iva = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('21.00'))
    base_imponible = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    cuota_iva = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    total_linea = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'))
    orden = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = 'Línea de factura'
        verbose_name_plural = 'Líneas de factura'
        ordering = ['factura', 'orden']

    def __str__(self):
        return f"{self.factura}: {self.descripcion[:50]}"

    def save(self, *args, **kwargs):
        self.calcular_totales()
        super().save(*args, **kwargs)

    def calcular_totales(self):
        subtotal = self.cantidad * self.precio_unitario
        if self.descuento > 0:
            subtotal -= subtotal * (self.descuento / 100)
        self.base_imponible = subtotal
        self.cuota_iva = subtotal * (self.tipo_iva / 100)
        self.total_linea = self.base_imponible + self.cuota_iva
        return self


class RemesaSEPA(models.Model):
    """Remesa de cobros SEPA (adeudos directos)."""

    class Estado(models.TextChoices):
        BORRADOR = 'borrador', 'Borrador'
        GENERADA = 'generada', 'Generada'
        ENVIADA = 'enviada', 'Enviada al banco'
        PROCESADA = 'procesada', 'Procesada'
        PARCIAL = 'parcial', 'Cobro parcial'
        RECHAZADA = 'rechazada', 'Rechazada'

    elaboradora = models.ForeignKey(
        'solicitudes.FarmaciaElaboradora',
        on_delete=models.PROTECT,
        related_name='remesas'
    )
    referencia = models.CharField(max_length=35, unique=True)
    fecha_creacion = models.DateField(auto_now_add=True)
    fecha_cobro = models.DateField()
    num_operaciones = models.PositiveIntegerField(default=0)
    importe_total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    estado = models.CharField(max_length=20, choices=Estado.choices, default=Estado.BORRADOR)
    archivo_xml = models.FileField(upload_to='remesas/%Y/%m/', null=True, blank=True)
    observaciones = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='remesas_creadas'
    )

    class Meta:
        verbose_name = 'Remesa SEPA'
        verbose_name_plural = 'Remesas SEPA'
        ordering = ['-fecha_creacion']

    def __str__(self):
        return f"Remesa {self.referencia}"

    def calcular_totales(self):
        operaciones = self.operaciones.all()
        self.num_operaciones = operaciones.count()
        self.importe_total = sum(op.importe for op in operaciones)
        return self


class OperacionRemesa(models.Model):
    """Operación individual dentro de una remesa SEPA."""
    remesa = models.ForeignKey(RemesaSEPA, on_delete=models.CASCADE, related_name='operaciones')
    factura = models.ForeignKey(Factura, on_delete=models.PROTECT, related_name='operaciones_remesa')
    importe = models.DecimalField(max_digits=12, decimal_places=2)
    referencia_mandato = models.CharField(max_length=35)
    concepto = models.CharField(max_length=140, blank=True)
    cobrada = models.BooleanField(default=False)
    fecha_cobro = models.DateField(null=True, blank=True)
    motivo_rechazo = models.CharField(max_length=200, blank=True)

    class Meta:
        verbose_name = 'Operación de remesa'
        verbose_name_plural = 'Operaciones de remesa'
        unique_together = ['remesa', 'factura']

    def __str__(self):
        return f"{self.remesa.referencia} - {self.factura}: {self.importe}€"


class EnvioAEAT(models.Model):
    """
    Registro de envíos a AEAT VERI*FACTU.

    Almacena el estado de cada intento de envío para:
    - Seguimiento de facturas enviadas/pendientes
    - Gestión de errores y reintentos
    - Auditoría de comunicaciones con AEAT
    """

    class Estado(models.TextChoices):
        PENDIENTE = 'pendiente', 'Pendiente de envío'
        ENVIANDO = 'enviando', 'Enviando...'
        CORRECTO = 'correcto', 'Aceptado'
        ERROR = 'error', 'Error'
        PARCIAL = 'parcial', 'Parcialmente correcto'

    class TipoEnvio(models.TextChoices):
        ALTA = 'alta', 'Alta de factura'
        BAJA = 'baja', 'Anulación'
        CONSULTA = 'consulta', 'Consulta'

    factura = models.ForeignKey(
        Factura,
        on_delete=models.CASCADE,
        related_name='envios_aeat'
    )

    # Estado del envío
    estado = models.CharField(
        max_length=20,
        choices=Estado.choices,
        default=Estado.PENDIENTE
    )
    tipo_envio = models.CharField(
        max_length=20,
        choices=TipoEnvio.choices,
        default=TipoEnvio.ALTA
    )

    # Respuesta de AEAT
    csv_aeat = models.CharField(
        max_length=50,
        blank=True,
        verbose_name='CSV AEAT',
        help_text='Código Seguro de Verificación'
    )
    estado_aeat = models.CharField(
        max_length=50,
        blank=True,
        verbose_name='Estado AEAT'
    )
    errores_json = models.JSONField(
        null=True,
        blank=True,
        verbose_name='Errores de AEAT'
    )
    respuesta_raw = models.TextField(
        blank=True,
        verbose_name='Respuesta completa'
    )

    # Control de reintentos
    intentos = models.PositiveIntegerField(default=0)
    proximo_reintento = models.DateTimeField(null=True, blank=True)

    # Entorno
    entorno = models.CharField(
        max_length=20,
        default='simulation',
        verbose_name='Entorno',
        help_text='simulation, testing, production'
    )

    # Auditoría
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    enviado_at = models.DateTimeField(null=True, blank=True)
    enviado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True
    )

    class Meta:
        verbose_name = 'Envío a AEAT'
        verbose_name_plural = 'Envíos a AEAT'
        ordering = ['-created_at']

    def __str__(self):
        return f"Envío {self.factura.numero_completo} - {self.get_estado_display()}"

    @property
    def tiene_errores(self):
        return self.errores_json and len(self.errores_json) > 0

    @property
    def puede_reintentar(self):
        return self.estado == self.Estado.ERROR and self.intentos < 3


class LoteEnvioAEAT(models.Model):
    """
    Lote de envíos a AEAT.

    Permite agrupar múltiples facturas en un solo envío batch.
    """

    class Estado(models.TextChoices):
        PREPARANDO = 'preparando', 'Preparando'
        ENVIANDO = 'enviando', 'Enviando...'
        COMPLETADO = 'completado', 'Completado'
        ERROR = 'error', 'Error'
        PARCIAL = 'parcial', 'Parcialmente completado'

    elaboradora = models.ForeignKey(
        'solicitudes.FarmaciaElaboradora',
        on_delete=models.CASCADE,
        related_name='lotes_aeat'
    )

    # Identificación
    referencia = models.CharField(max_length=50, unique=True)
    descripcion = models.CharField(max_length=200, blank=True)

    # Estado
    estado = models.CharField(
        max_length=20,
        choices=Estado.choices,
        default=Estado.PREPARANDO
    )

    # Métricas
    total_facturas = models.PositiveIntegerField(default=0)
    facturas_correctas = models.PositiveIntegerField(default=0)
    facturas_error = models.PositiveIntegerField(default=0)

    # Entorno
    entorno = models.CharField(
        max_length=20,
        default='simulation',
        verbose_name='Entorno'
    )

    # Auditoría
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completado_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True
    )

    class Meta:
        verbose_name = 'Lote de envío AEAT'
        verbose_name_plural = 'Lotes de envío AEAT'
        ordering = ['-created_at']

    def __str__(self):
        return f"Lote {self.referencia} - {self.get_estado_display()}"


class RegistroEventoLedger(models.Model):
    """Registro de eventos para cumplimiento VERI*FACTU (log inmutable)."""

    class TipoEvento(models.TextChoices):
        FACTURA_CREADA = 'factura_creada', 'Factura creada'
        FACTURA_EMITIDA = 'factura_emitida', 'Factura emitida'
        FACTURA_ANULADA = 'factura_anulada', 'Factura anulada'
        FACTURA_ENVIADA_AEAT = 'factura_enviada_aeat', 'Enviada a AEAT'
        REMESA_CREADA = 'remesa_creada', 'Remesa creada'
        REMESA_ENVIADA = 'remesa_enviada', 'Remesa enviada'
        ERROR = 'error', 'Error'
        # FAQ 15: Registro de anomalías de encadenamiento
        # NUNCA deben interrumpir la facturación, solo se registran
        ANOMALIA_ENCADENAMIENTO = 'anomalia_encadenamiento', 'Anomalía de encadenamiento'

    timestamp = models.DateTimeField(auto_now_add=True)
    tipo = models.CharField(max_length=30, choices=TipoEvento.choices)
    factura = models.ForeignKey(Factura, on_delete=models.SET_NULL, null=True, blank=True, related_name='eventos')
    remesa = models.ForeignKey(RemesaSEPA, on_delete=models.SET_NULL, null=True, blank=True, related_name='eventos')
    descripcion = models.TextField()
    datos_json = models.JSONField(null=True, blank=True)
    hash_evento = models.CharField(max_length=64, blank=True)
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        verbose_name = 'Registro de evento'
        verbose_name_plural = 'Registro de eventos'
        ordering = ['-timestamp']

    def __str__(self):
        return f"{self.timestamp}: {self.get_tipo_display()}"
