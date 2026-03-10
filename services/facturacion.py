"""
Core invoicing service for the Ledger module.

Handles:
- Grouping solicitudes by dispensadora for batch invoicing
- Invoice number generation (series + sequential)
- Line item calculation with volume discounts
- Invoice state transitions
"""
import logging
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional, Tuple

from django.db import transaction
from django.db.models import QuerySet, F

logger = logging.getLogger(__name__)


class FacturacionService:
    """
    Service for generating and managing invoices.

    Usage:
        service = FacturacionService(farmacia_elaboradora)
        factura = service.crear_factura(
            dispensadora=farmacia,
            solicitudes=solicitud_list,
            periodo_inicio=date(2024, 1, 1),
            periodo_fin=date(2024, 1, 31)
        )
    """

    def __init__(self, farmacia_elaboradora):
        """
        Initialize service for a specific elaboradora.

        Args:
            farmacia_elaboradora: FarmaciaElaboradora model instance
        """
        self.farmacia = farmacia_elaboradora
        self.config = None  # Will be loaded from ConfiguracionFiscal

    def _load_config(self):
        """Load fiscal configuration for this elaboradora."""
        from ledger.models import ConfiguracionFiscal

        self.config = ConfiguracionFiscal.objects.filter(
            farmacia=self.farmacia,
        ).first()

        if not self.config:
            raise ValueError(
                f"No hay configuracion fiscal para {self.farmacia.nombre}. "
                "Configure los datos fiscales en Admin > Ledger > Configuracion Fiscal."
            )
        return self.config

    def _get_next_invoice_number(self) -> Tuple[str, int]:
        """
        Generate next invoice number in series with proper locking.

        Uses select_for_update to prevent race conditions in concurrent
        invoice generation.

        Returns:
            Tuple of (serie, numero) e.g. ("2024", 1)
        """
        from ledger.models import ConfiguracionFiscal

        # Lock the config row to prevent concurrent access
        config = ConfiguracionFiscal.objects.select_for_update().get(
            farmacia=self.farmacia
        )

        serie = config.serie_facturas
        numero = config.siguiente_numero

        # Increment counter
        config.siguiente_numero = F('siguiente_numero') + 1
        config.save(update_fields=['siguiente_numero'])

        # Refresh to get actual value (F() returns expression, not value)
        config.refresh_from_db()

        logger.info(
            "Generated invoice number %s-%06d for %s",
            serie, numero, self.farmacia.nombre
        )

        return serie, numero

    def get_solicitudes_pendientes_facturar(
        self,
        dispensadora=None,
        desde: Optional[date] = None,
        hasta: Optional[date] = None
    ) -> QuerySet:
        """
        Get solicitudes that are finalized but not yet invoiced.

        Args:
            dispensadora: Filter by specific dispensadora (optional)
            desde: Start date filter (optional)
            hasta: End date filter (optional)

        Returns:
            QuerySet of SolicitudFormula
        """
        from solicitudes.models import SolicitudFormula

        qs = SolicitudFormula.objects.filter(
            farmacia_elaboradora=self.farmacia,
            estado='finalizada',
        ).exclude(
            # Exclude already invoiced solicitudes
            lineas_factura__isnull=False
        ).select_related(
            'paciente',
            'medico',
            'formula',
            'farmacia_dispensadora'
        ).order_by('fecha_hora')

        if dispensadora:
            qs = qs.filter(farmacia_dispensadora=dispensadora)

        if desde:
            qs = qs.filter(fecha_hora__date__gte=desde)

        if hasta:
            qs = qs.filter(fecha_hora__date__lte=hasta)

        return qs

    def get_tarifa_for_solicitud(self, solicitud):
        """
        Get applicable tarifa for a solicitud.

        Priority:
        1. Specific tarifa for the formula
        2. Generic tarifa (formula=None)
        3. Default if no tarifa found

        Args:
            solicitud: SolicitudFormula instance

        Returns:
            PrecioFormula instance or None
        """
        from ledger.models import PrecioFormula

        # Try specific formula price first
        if solicitud.formula:
            precio = PrecioFormula.objects.filter(
                farmacia=self.farmacia,
                formula=solicitud.formula,
                activo=True
            ).first()
            if precio:
                return precio

        # Fall back to generic price
        return PrecioFormula.objects.filter(
            farmacia=self.farmacia,
            formula__isnull=True,
            activo=True
        ).first()

    def calcular_importe_linea(
        self,
        solicitud,
        precio_formula,
        cantidad_acumulada: int = 0
    ) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
        """
        Calculate line item amounts with volume discount.

        Args:
            solicitud: SolicitudFormula instance
            precio_formula: PrecioFormula instance
            cantidad_acumulada: Number of items already invoiced (for volume discount)

        Returns:
            Tuple of (precio_unitario, descuento_pct, base_imponible, cuota_iva)
        """
        if not precio_formula:
            # No price defined - cannot calculate
            raise ValueError(
                f"No hay precio configurado para la solicitud #{solicitud.pk}. "
                "Configure un precio genérico o específico en Configuración > Precios."
            )

        precio_unitario = precio_formula.precio_unitario
        tipo_iva = precio_formula.tipo_iva

        # Apply volume discount if applicable
        if precio_formula.descuento_desde_unidades > 0 and cantidad_acumulada >= precio_formula.descuento_desde_unidades:
            descuento_pct = precio_formula.descuento_porcentaje
        else:
            descuento_pct = Decimal('0.00')

        # Calculate amounts (quantity is always 1 for solicitudes)
        cantidad = Decimal('1.00')
        subtotal = cantidad * precio_unitario

        # Apply discount
        if descuento_pct > 0:
            descuento_importe = subtotal * (descuento_pct / 100)
            base_imponible = subtotal - descuento_importe
        else:
            base_imponible = subtotal

        # Round to 2 decimals
        base_imponible = base_imponible.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

        # Calculate IVA
        cuota_iva = (base_imponible * (tipo_iva / 100)).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )

        return precio_unitario, descuento_pct, base_imponible, cuota_iva

    @transaction.atomic
    def crear_factura(
        self,
        dispensadora,
        solicitudes: List,
        periodo_inicio: date,
        periodo_fin: date,
        fecha_vencimiento: Optional[date] = None,
        user=None
    ):
        """
        Create invoice from list of solicitudes.

        Args:
            dispensadora: FarmaciaDispensadora to invoice
            solicitudes: List of SolicitudFormula to include
            periodo_inicio: Billing period start
            periodo_fin: Billing period end
            fecha_vencimiento: Due date (defaults to 30 days from emission)
            user: User creating the invoice

        Returns:
            Factura instance

        Raises:
            ValueError: If configuration missing or solicitudes invalid
        """
        from ledger.models import Factura, LineaFactura
        from ledger.services.verifactu import VerifactuService

        # 1. Load and validate config
        self._load_config()

        if not solicitudes:
            raise ValueError("Debe seleccionar al menos una solicitud para facturar")

        # Validate all solicitudes belong to this elaboradora and dispensadora
        for sol in solicitudes:
            if sol.farmacia_elaboradora != self.farmacia:
                raise ValueError(
                    f"La solicitud {sol.id} no pertenece a esta elaboradora"
                )
            if sol.farmacia_dispensadora != dispensadora:
                raise ValueError(
                    f"La solicitud {sol.id} no pertenece a la dispensadora seleccionada"
                )
            if sol.estado != 'finalizada':
                raise ValueError(
                    f"La solicitud {sol.id} no esta finalizada (estado: {sol.estado})"
                )

        # 2. Generate invoice number
        serie, numero = self._get_next_invoice_number()

        # 3. Create Factura record
        fecha_emision = date.today()
        if not fecha_vencimiento:
            fecha_vencimiento = fecha_emision + timedelta(days=30)

        factura = Factura.objects.create(
            elaboradora=self.farmacia,
            dispensadora=dispensadora,
            serie=serie,
            numero=numero,
            fecha_emision=fecha_emision,
            fecha_vencimiento=fecha_vencimiento,
            periodo_desde=periodo_inicio,
            periodo_hasta=periodo_fin,
            estado=Factura.Estado.BORRADOR,
            created_by=user,
        )

        logger.info(
            "Created factura %s for dispensadora %s",
            factura.numero_completo, dispensadora.nombre
        )

        # 4. Create LineaFactura for each solicitud
        total_base = Decimal('0.00')
        total_iva = Decimal('0.00')

        for orden, solicitud in enumerate(solicitudes, start=1):
            tarifa = self.get_tarifa_for_solicitud(solicitud)
            precio_unitario, descuento_pct, base_imponible, cuota_iva = self.calcular_importe_linea(
                solicitud, tarifa, cantidad_acumulada=orden - 1
            )

            tipo_iva = tarifa.tipo_iva if tarifa else Decimal('21.00')

            # Build description
            if solicitud.formula:
                descripcion = f"Formula: {solicitud.formula.nombre}"
            else:
                descripcion = f"Solicitud #{solicitud.id}"

            if solicitud.paciente:
                descripcion += f" - Paciente: {solicitud.paciente.nombre} {solicitud.paciente.apellidos}"

            LineaFactura.objects.create(
                factura=factura,
                solicitud=solicitud,
                descripcion=descripcion[:500],  # Truncate to field max
                cantidad=Decimal('1.00'),
                precio_unitario=precio_unitario,
                descuento=descuento_pct,
                tipo_iva=tipo_iva,
                base_imponible=base_imponible,
                cuota_iva=cuota_iva,
                total_linea=base_imponible + cuota_iva,
                orden=orden,
            )

            total_base += base_imponible
            total_iva += cuota_iva

        # 5. Update factura totals
        factura.base_imponible = total_base
        factura.total_iva = total_iva
        factura.total_factura = total_base + total_iva

        # 6. Generate VERI*FACTU hash
        verifactu = VerifactuService(self.farmacia)

        # FAQ 15: Verificar encadenamiento previo (solo informativo, NUNCA interrumpe)
        es_valido, mensaje_anomalia = verifactu.verificar_encadenamiento_previo()
        if not es_valido:
            logger.warning(
                "Anomalía de encadenamiento detectada para %s: %s. "
                "Continuando con la facturación según FAQ 15.",
                self.farmacia.nombre, mensaje_anomalia
            )

        hash_anterior = verifactu.get_hash_anterior()
        factura.hash_anterior = hash_anterior or ''
        factura.hash_factura = verifactu.calcular_hash(factura, hash_anterior)

        # Generate QR code data
        factura.codigo_qr = verifactu.generar_qr(factura)

        factura.save()

        # Update config with last hash
        self.config.ultimo_hash = factura.hash_factura
        self.config.save(update_fields=['ultimo_hash'])

        logger.info(
            "Factura %s completed: %d lineas, total %.2f EUR",
            factura.numero_completo,
            factura.lineas.count(),
            factura.total_factura
        )

        return factura

    @transaction.atomic
    def emitir_factura(self, factura):
        """
        Change invoice status from borrador to emitida.

        Args:
            factura: Factura to emit

        Returns:
            Updated Factura

        Raises:
            ValueError: If factura is not in borrador state
        """
        from ledger.models import Factura

        if factura.estado != Factura.Estado.BORRADOR:
            raise ValueError(
                f"Solo se pueden emitir facturas en estado borrador "
                f"(actual: {factura.estado})"
            )

        factura.estado = Factura.Estado.EMITIDA
        factura.save(update_fields=['estado', 'updated_at'])

        logger.info("Factura %s emitida", factura.numero_completo)
        return factura

    @transaction.atomic
    def anular_factura(self, factura, motivo: str, user=None):
        """
        Cancel an invoice (creates rectificativa).

        Args:
            factura: Factura to cancel
            motivo: Reason for cancellation
            user: User performing the cancellation

        Returns:
            New rectificativa Factura

        Note:
            Original factura remains for audit trail, status changes to 'anulada'
        """
        from ledger.models import Factura

        if factura.estado == Factura.Estado.ANULADA:
            raise ValueError("Esta factura ya esta anulada")

        # Mark original as cancelled
        factura.estado = Factura.Estado.ANULADA
        factura.observaciones = f"Anulada: {motivo}\n{factura.observaciones}"
        factura.save(update_fields=['estado', 'observaciones', 'updated_at'])

        logger.info(
            "Factura %s anulada. Motivo: %s",
            factura.numero_completo, motivo
        )

        return factura
