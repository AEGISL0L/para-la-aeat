"""
Forms for the Ledger (B2B Invoicing) module.

Security: These forms provide proper validation and sanitization
of user input, preventing mass assignment and injection attacks.
"""
from datetime import date, timedelta

from django import forms
from django.core.exceptions import ValidationError

from solicitudes.models import FarmaciaDispensadora, SolicitudFormula


class FacturaCreateForm(forms.Form):
    """Form for creating a new invoice from solicitudes."""

    dispensadora_id = forms.IntegerField(
        required=True,
        min_value=1,
        error_messages={
            'required': 'Debe seleccionar una dispensadora.',
            'invalid': 'ID de dispensadora no válido.',
            'min_value': 'ID de dispensadora no válido.',
        }
    )
    periodo_desde = forms.DateField(
        required=True,
        error_messages={
            'required': 'Debe especificar la fecha de inicio del periodo.',
            'invalid': 'Formato de fecha no válido. Use AAAA-MM-DD.',
        }
    )
    periodo_hasta = forms.DateField(
        required=True,
        error_messages={
            'required': 'Debe especificar la fecha de fin del periodo.',
            'invalid': 'Formato de fecha no válido. Use AAAA-MM-DD.',
        }
    )
    solicitud_ids = forms.CharField(
        required=True,
        error_messages={
            'required': 'Debe seleccionar al menos una solicitud.',
        }
    )

    def __init__(self, *args, elaboradora=None, **kwargs):
        """Initialize form with elaboradora context."""
        super().__init__(*args, **kwargs)
        self.elaboradora = elaboradora
        self._dispensadora = None
        self._solicitudes = []

    def clean_dispensadora_id(self):
        """Validate and fetch dispensadora."""
        dispensadora_id = self.cleaned_data['dispensadora_id']

        try:
            self._dispensadora = FarmaciaDispensadora.objects.get(pk=dispensadora_id)
        except FarmaciaDispensadora.DoesNotExist:
            raise ValidationError('Dispensadora no encontrada.')

        # Security: Verify dispensadora has relationship with elaboradora
        if self.elaboradora:
            has_relationship = SolicitudFormula.objects.filter(
                farmacia_elaboradora=self.elaboradora,
                farmacia_dispensadora=self._dispensadora
            ).exists()
            if not has_relationship:
                raise ValidationError(
                    'No tiene relación comercial con esta dispensadora.'
                )

        return dispensadora_id

    def clean_periodo_hasta(self):
        """Validate periodo_hasta is not before periodo_desde."""
        periodo_hasta = self.cleaned_data.get('periodo_hasta')
        periodo_desde = self.cleaned_data.get('periodo_desde')

        if periodo_desde and periodo_hasta:
            if periodo_hasta < periodo_desde:
                raise ValidationError(
                    'La fecha de fin no puede ser anterior a la fecha de inicio.'
                )
            if periodo_hasta > date.today():
                raise ValidationError(
                    'La fecha de fin no puede ser futura.'
                )

        return periodo_hasta

    def clean_solicitud_ids(self):
        """Validate and fetch solicitudes."""
        # Handle both comma-separated string and list from getlist
        raw_ids = self.data.getlist('solicitud_ids')
        if not raw_ids:
            raise ValidationError('Debe seleccionar al menos una solicitud.')

        # Parse and validate IDs
        solicitud_ids = []
        for raw_id in raw_ids:
            try:
                solicitud_id = int(raw_id)
                if solicitud_id > 0:
                    solicitud_ids.append(solicitud_id)
            except (ValueError, TypeError):
                pass

        if not solicitud_ids:
            raise ValidationError('Debe seleccionar al menos una solicitud válida.')

        return solicitud_ids

    def clean(self):
        """Cross-field validation and fetch solicitudes."""
        cleaned_data = super().clean()

        if not self.elaboradora:
            raise ValidationError('Error interno: elaboradora no definida.')

        solicitud_ids = cleaned_data.get('solicitud_ids', [])
        if not solicitud_ids:
            return cleaned_data

        # Fetch and validate solicitudes belong to correct elaboradora/dispensadora
        self._solicitudes = list(SolicitudFormula.objects.filter(
            id__in=solicitud_ids,
            farmacia_elaboradora=self.elaboradora,
            farmacia_dispensadora=self._dispensadora,
            estado='finalizada'
        ))

        if not self._solicitudes:
            raise ValidationError(
                'Las solicitudes seleccionadas no son válidas o ya fueron facturadas.'
            )

        if len(self._solicitudes) != len(solicitud_ids):
            raise ValidationError(
                f'Solo {len(self._solicitudes)} de {len(solicitud_ids)} solicitudes son válidas.'
            )

        return cleaned_data

    def get_dispensadora(self):
        """Return validated dispensadora instance."""
        return self._dispensadora

    def get_solicitudes(self):
        """Return validated solicitudes queryset."""
        return self._solicitudes


class RemesaCreateForm(forms.Form):
    """Form for creating a new SEPA remittance batch."""

    fecha_cobro = forms.DateField(
        required=True,
        error_messages={
            'required': 'Debe especificar la fecha de cobro.',
            'invalid': 'Formato de fecha no válido. Use AAAA-MM-DD.',
        }
    )
    factura_ids = forms.CharField(
        required=True,
        error_messages={
            'required': 'Debe seleccionar al menos una factura.',
        }
    )

    def __init__(self, *args, elaboradora=None, **kwargs):
        """Initialize form with elaboradora context."""
        super().__init__(*args, **kwargs)
        self.elaboradora = elaboradora
        self._facturas = []

    def clean_fecha_cobro(self):
        """Validate fecha_cobro is at least 1 business day in future."""
        fecha_cobro = self.cleaned_data['fecha_cobro']
        min_fecha = date.today() + timedelta(days=1)

        if fecha_cobro < min_fecha:
            raise ValidationError(
                'La fecha de cobro debe ser al menos 1 día hábil desde hoy.'
            )

        # Max 60 days in future
        max_fecha = date.today() + timedelta(days=60)
        if fecha_cobro > max_fecha:
            raise ValidationError(
                'La fecha de cobro no puede ser más de 60 días en el futuro.'
            )

        return fecha_cobro

    def clean_factura_ids(self):
        """Validate and parse factura IDs."""
        raw_ids = self.data.getlist('factura_ids')
        if not raw_ids:
            raise ValidationError('Debe seleccionar al menos una factura.')

        factura_ids = []
        for raw_id in raw_ids:
            try:
                factura_id = int(raw_id)
                if factura_id > 0:
                    factura_ids.append(factura_id)
            except (ValueError, TypeError):
                pass

        if not factura_ids:
            raise ValidationError('Debe seleccionar al menos una factura válida.')

        return factura_ids

    def clean(self):
        """Cross-field validation and fetch facturas."""
        from ledger.models import Factura

        cleaned_data = super().clean()

        if not self.elaboradora:
            raise ValidationError('Error interno: elaboradora no definida.')

        factura_ids = cleaned_data.get('factura_ids', [])
        if not factura_ids:
            return cleaned_data

        # Fetch and validate facturas belong to elaboradora and are in valid state
        self._facturas = list(Factura.objects.filter(
            id__in=factura_ids,
            elaboradora=self.elaboradora,
            estado__in=[Factura.Estado.EMITIDA, Factura.Estado.ENVIADA]
        ).select_related('dispensadora'))

        if not self._facturas:
            raise ValidationError(
                'Las facturas seleccionadas no son válidas o no están pendientes de cobro.'
            )

        if len(self._facturas) != len(factura_ids):
            raise ValidationError(
                f'Solo {len(self._facturas)} de {len(factura_ids)} facturas son válidas.'
            )

        # Validate all dispensadoras have bank details
        from ledger.models import DatosBancariosDispensadora
        for factura in self._facturas:
            if not DatosBancariosDispensadora.objects.filter(
                farmacia=factura.dispensadora,
                activo=True
            ).exists():
                raise ValidationError(
                    f'La dispensadora {factura.dispensadora.nombre} no tiene '
                    f'datos bancarios SEPA configurados.'
                )

        return cleaned_data

    def get_facturas(self):
        """Return validated facturas list."""
        return self._facturas
