"""
Views for the Ledger (B2B Invoicing) module.

All views require:
1. User authentication
2. SiteConfiguration.enable_ledger = True
3. Elaboradora role (owner/staff of an elaboradora farmacia)

Views are organized into:
- Dashboard: Overview of invoicing status
- Configuracion: Fiscal settings management
- Tarifas: Formula pricing
- Facturas: Invoice generation and viewing
- Remesas: SEPA direct debit batch management
- API: JSON endpoints for HTMX/Ajax calls
"""
import logging
import json
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import models
from django.db.models import Sum, Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.text import slugify
from django.views.decorators.http import require_GET, require_POST

from solicitudes.models import SiteConfiguration, FarmaciaElaboradora, FarmaciaDispensadora

logger = logging.getLogger(__name__)


def ledger_required(view_func):
    """
    Decorator that checks if ledger module is enabled and user has access.

    Returns 404 if:
    - SiteConfiguration.enable_ledger is False
    - User doesn't have access (per-user restrictions)
    - User doesn't have elaboradora access (explicit assignment required)

    Security: All users (including staff/superusers) must be explicitly
    associated with an elaboradora to access ledger views. This prevents
    privilege escalation attacks where a staff user could access any
    elaboradora's financial data.
    """
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        config = SiteConfiguration.get_config()

        # Check module enabled AND user-specific access
        if not config.user_can_access_module(request.user, 'ledger'):
            raise Http404("El modulo de facturacion no esta habilitado o no tienes acceso")

        # Security: ALL users need explicit elaboradora assignment
        # (no bypass for staff/superuser to prevent privilege escalation)
        elaboradoras = FarmaciaElaboradora.objects.filter(usuarios=request.user)
        if not elaboradoras.exists():
            raise Http404("Acceso restringido a farmacias elaboradoras")

        return view_func(request, *args, **kwargs)
    return wrapper


def get_user_elaboradora(user):
    """
    Get the user's associated elaboradora.

    Security: Users (including staff/superusers) must be explicitly associated
    with an elaboradora to access its ledger data. This prevents privilege
    escalation where a staff user could access any elaboradora's financial data.

    For superusers who need to manage multiple elaboradoras, they should be
    explicitly added to each elaboradora's usuarios relationship, or use the
    Django admin interface instead.
    """
    return FarmaciaElaboradora.objects.filter(usuarios=user).first()


# ===========================================
# Dashboard
# ===========================================

@login_required
@ledger_required
def dashboard(request):
    """Main ledger dashboard showing invoicing overview."""
    from ledger.models import Factura, ConfiguracionFiscal, PrecioFormula
    from ledger.services.facturacion import FacturacionService

    elaboradora = get_user_elaboradora(request.user)

    # Check if config exists and has required SEPA data
    config = ConfiguracionFiscal.objects.filter(farmacia=elaboradora).first()
    has_config = config is not None
    has_sepa_config = has_config and config.iban and config.bic
    has_precios = PrecioFormula.objects.filter(farmacia=elaboradora, activo=True).exists()

    # Get stats
    stats = {
        'total_facturas': 0,
        'facturas_pendientes': 0,
        'total_facturado': 0,
        'solicitudes_sin_facturar': 0,
    }

    recent_facturas = []

    if elaboradora:
        stats['total_facturas'] = Factura.objects.filter(elaboradora=elaboradora).count()
        stats['facturas_pendientes'] = Factura.objects.filter(
            elaboradora=elaboradora,
            estado__in=[Factura.Estado.BORRADOR, Factura.Estado.EMITIDA, Factura.Estado.ENVIADA]
        ).count()
        stats['total_facturado'] = Factura.objects.filter(
            elaboradora=elaboradora,
            estado__in=[Factura.Estado.EMITIDA, Factura.Estado.ENVIADA, Factura.Estado.COBRADA]
        ).aggregate(total=Sum('total_factura'))['total'] or 0

        if has_config:
            service = FacturacionService(elaboradora)
            stats['solicitudes_sin_facturar'] = service.get_solicitudes_pendientes_facturar().count()

        # Get recent invoices for the dashboard
        recent_facturas = Factura.objects.filter(
            elaboradora=elaboradora
        ).select_related('dispensadora').order_by('-fecha_emision', '-id')[:5]

    context = {
        'title': 'Facturacion B2B',
        'elaboradora': elaboradora,
        'has_config': has_config,
        'has_sepa_config': has_sepa_config,
        'has_precios': has_precios,
        'config': config,
        'stats': stats,
        'recent_facturas': recent_facturas,
    }
    return render(request, 'ledger/dashboard.html', context)


# ===========================================
# Configuracion Fiscal
# ===========================================

@login_required
@ledger_required
def configuracion_fiscal(request):
    """Manage fiscal configuration (NIF, address, certificate, IBAN)."""
    from ledger.models import ConfiguracionFiscal

    elaboradora = get_user_elaboradora(request.user)

    # Get or create configuration for this elaboradora
    config, created = ConfiguracionFiscal.objects.get_or_create(
        farmacia=elaboradora,
        defaults={
            'razon_social': elaboradora.nombre,
            'nif': elaboradora.nif or '',
            'direccion_fiscal': elaboradora.direccion or '',
        }
    )

    if request.method == 'POST':
        # Update fiscal data
        config.razon_social = request.POST.get('razon_social', config.razon_social)
        config.nif = request.POST.get('nif', config.nif)
        config.direccion_fiscal = request.POST.get('direccion_fiscal', config.direccion_fiscal)
        config.codigo_postal = request.POST.get('codigo_postal', config.codigo_postal)
        config.localidad = request.POST.get('localidad', config.localidad)
        config.provincia = request.POST.get('provincia', config.provincia)

        # Invoice series
        config.serie_facturas = request.POST.get('serie_facturas', config.serie_facturas)
        siguiente = request.POST.get('siguiente_numero')
        if siguiente and siguiente.isdigit():
            config.siguiente_numero = int(siguiente)

        # IVA config
        tipo_iva = request.POST.get('tipo_iva_default')
        if tipo_iva:
            try:
                config.tipo_iva_default = Decimal(tipo_iva)
            except (ValueError, InvalidOperation):
                pass
        config.exento_iva = request.POST.get('exento_iva') == 'on'

        # Bank data
        config.iban = request.POST.get('iban', config.iban)
        config.bic = request.POST.get('bic', config.bic)
        config.identificador_acreedor = request.POST.get('identificador_acreedor', config.identificador_acreedor)

        # Certificate (file upload)
        if 'certificado_digital' in request.FILES:
            config.certificado_digital = request.FILES['certificado_digital']
        password = request.POST.get('password_certificado')
        if password:
            config.password_certificado = password

        config.save()
        messages.success(request, 'Configuración fiscal guardada correctamente.')
        return redirect('ledger:configuracion_fiscal')

    context = {
        'title': 'Configuración Fiscal',
        'config': config,
        'created': created,
    }
    return render(request, 'ledger/configuracion_fiscal.html', context)


# ===========================================
# Tarifas
# ===========================================

@login_required
@ledger_required
def precios_list(request):
    """List formula pricing."""
    from ledger.models import PrecioFormula, ConfiguracionPrecios

    elaboradora = get_user_elaboradora(request.user)

    # Get pricing configuration
    config_precios = ConfiguracionPrecios.objects.filter(farmacia=elaboradora).first()

    # Get all prices for this elaboradora
    precios = PrecioFormula.objects.filter(
        farmacia=elaboradora
    ).select_related('formula').order_by('-activo', 'descripcion')

    context = {
        'title': 'Precios de Fórmulas',
        'precios': precios,
        'config_precios': config_precios,
        'elaboradora': elaboradora,
    }
    return render(request, 'ledger/precios_list.html', context)


@login_required
@ledger_required
def precio_create(request):
    """Create a new formula price."""
    from ledger.models import PrecioFormula, ConfiguracionPrecios, FormaFarmaceutica
    from solicitudes.models import Formula

    elaboradora = get_user_elaboradora(request.user)

    # Get or create pricing configuration with defaults
    config_precios, _ = ConfiguracionPrecios.objects.get_or_create(
        farmacia=elaboradora
    )

    if request.method == 'POST':
        try:
            # Create new price
            precio = PrecioFormula(
                farmacia=elaboradora,
                descripcion=request.POST.get('descripcion', '').strip(),
                forma_farmaceutica=request.POST.get('forma_farmaceutica', 'otra'),
                tipo_precio=request.POST.get('tipo_precio', 'fijo'),
                tipo_iva=Decimal(request.POST.get('tipo_iva', str(config_precios.iva_default))),
                activo=request.POST.get('activo') == 'on',
            )

            # Formula (optional)
            formula_id = request.POST.get('formula')
            if formula_id:
                precio.formula = Formula.objects.get(pk=formula_id)

            # Precio unitario (required)
            precio_unitario = request.POST.get('precio_unitario', '').replace(',', '.')
            precio.precio_unitario = Decimal(precio_unitario) if precio_unitario else Decimal('0')

            # Optional cost breakdown
            for field in ['coste_materias_primas', 'coste_acondicionamiento',
                         'honorarios_elaboracion', 'otros_costes', 'margen_aplicado']:
                value = request.POST.get(field, '').replace(',', '.')
                if value:
                    setattr(precio, field, Decimal(value))

            # Time and difficulty
            tiempo = request.POST.get('tiempo_elaboracion_minutos')
            if tiempo:
                precio.tiempo_elaboracion_minutos = int(tiempo)
            precio.dificultad = request.POST.get('dificultad', 'media')

            # Volume discount
            descuento_desde = request.POST.get('descuento_desde_unidades')
            if descuento_desde:
                precio.descuento_desde_unidades = int(descuento_desde)
            descuento_pct = request.POST.get('descuento_porcentaje', '').replace(',', '.')
            if descuento_pct:
                precio.descuento_porcentaje = Decimal(descuento_pct)

            # Notes
            precio.notas = request.POST.get('notas', '')

            precio.save()
            messages.success(request, f'Precio "{precio.descripcion}" creado correctamente.')
            return redirect('ledger:precios_list')

        except Exception as e:
            messages.error(request, f'Error al crear precio: {e}')

    # GET: Show form
    formulas = Formula.objects.all().order_by('nombre')

    context = {
        'title': 'Nuevo Precio',
        'config_precios': config_precios,
        'formulas': formulas,
        'formas_farmaceuticas': FormaFarmaceutica.choices,
        'dificultades': PrecioFormula.Dificultad.choices,
    }
    return render(request, 'ledger/precio_form.html', context)


@login_required
@ledger_required
def precio_detail(request, pk):
    """View price details."""
    from ledger.models import PrecioFormula

    elaboradora = get_user_elaboradora(request.user)
    precio = get_object_or_404(PrecioFormula, pk=pk, farmacia=elaboradora)

    context = {
        'title': f'Precio: {precio.descripcion}',
        'precio': precio,
    }
    return render(request, 'ledger/precio_detail.html', context)


@login_required
@ledger_required
def precio_edit(request, pk):
    """Edit an existing price."""
    from ledger.models import PrecioFormula, ConfiguracionPrecios, FormaFarmaceutica
    from solicitudes.models import Formula

    elaboradora = get_user_elaboradora(request.user)
    precio = get_object_or_404(PrecioFormula, pk=pk, farmacia=elaboradora)
    config_precios = ConfiguracionPrecios.objects.filter(farmacia=elaboradora).first()

    if request.method == 'POST':
        try:
            precio.descripcion = request.POST.get('descripcion', '').strip()
            precio.forma_farmaceutica = request.POST.get('forma_farmaceutica', 'otra')
            precio.tipo_precio = request.POST.get('tipo_precio', 'fijo')
            precio.tipo_iva = Decimal(request.POST.get('tipo_iva', '4'))
            precio.activo = request.POST.get('activo') == 'on'

            # Formula
            formula_id = request.POST.get('formula')
            precio.formula = Formula.objects.get(pk=formula_id) if formula_id else None

            # Precio unitario
            precio_unitario = request.POST.get('precio_unitario', '').replace(',', '.')
            precio.precio_unitario = Decimal(precio_unitario) if precio_unitario else Decimal('0')

            # Cost breakdown
            for field in ['coste_materias_primas', 'coste_acondicionamiento',
                         'honorarios_elaboracion', 'otros_costes', 'margen_aplicado']:
                value = request.POST.get(field, '').replace(',', '.')
                setattr(precio, field, Decimal(value) if value else None)

            # Time and difficulty
            tiempo = request.POST.get('tiempo_elaboracion_minutos')
            precio.tiempo_elaboracion_minutos = int(tiempo) if tiempo else None
            precio.dificultad = request.POST.get('dificultad', 'media')

            # Volume discount
            descuento_desde = request.POST.get('descuento_desde_unidades')
            precio.descuento_desde_unidades = int(descuento_desde) if descuento_desde else 0
            descuento_pct = request.POST.get('descuento_porcentaje', '').replace(',', '.')
            precio.descuento_porcentaje = Decimal(descuento_pct) if descuento_pct else Decimal('0')

            precio.notas = request.POST.get('notas', '')

            precio.save()
            messages.success(request, f'Precio "{precio.descripcion}" actualizado.')
            return redirect('ledger:precios_list')

        except Exception as e:
            messages.error(request, f'Error al actualizar: {e}')

    formulas = Formula.objects.all().order_by('nombre')

    context = {
        'title': f'Editar: {precio.descripcion}',
        'precio': precio,
        'config_precios': config_precios,
        'formulas': formulas,
        'formas_farmaceuticas': FormaFarmaceutica.choices,
        'dificultades': PrecioFormula.Dificultad.choices,
    }
    return render(request, 'ledger/precio_form.html', context)


@login_required
@ledger_required
def precios_config(request):
    """Configure pricing parameters."""
    from ledger.models import ConfiguracionPrecios
    from elaboracion.models import EstadisticasTiempoFormula

    elaboradora = get_user_elaboradora(request.user)
    config, created = ConfiguracionPrecios.objects.get_or_create(farmacia=elaboradora)

    # Get telemetry statistics
    estadisticas_tiempo = EstadisticasTiempoFormula.objects.filter(
        farmacia=elaboradora
    ).order_by('-num_elaboraciones')[:10]

    if request.method == 'POST':
        try:
            config.factor_p = Decimal(request.POST.get('factor_p', '1').replace(',', '.'))
            config.margen_default = Decimal(request.POST.get('margen_default', '30').replace(',', '.'))
            config.iva_default = Decimal(request.POST.get('iva_default', '4').replace(',', '.'))
            config.recargo_urgencia = Decimal(request.POST.get('recargo_urgencia', '25').replace(',', '.'))
            config.importe_minimo = Decimal(request.POST.get('importe_minimo', '0').replace(',', '.'))

            coste_farm = request.POST.get('coste_hora_farmaceutico', '').replace(',', '.')
            config.coste_hora_farmaceutico = Decimal(coste_farm) if coste_farm else None

            coste_tec = request.POST.get('coste_hora_tecnico', '').replace(',', '.')
            config.coste_hora_tecnico = Decimal(coste_tec) if coste_tec else None

            config.save()
            messages.success(request, 'Configuración de precios guardada.')
            return redirect('ledger:precios_list')

        except Exception as e:
            messages.error(request, f'Error: {e}')

    context = {
        'title': 'Configuración de Precios',
        'config': config,
        'estadisticas_tiempo': estadisticas_tiempo,
    }
    return render(request, 'ledger/precios_config.html', context)


@login_required
@ledger_required
@require_POST
def sincronizar_telemetria(request):
    """Sync telemetry data with prices."""
    from elaboracion.services import TelemetriaService

    elaboradora = get_user_elaboradora(request.user)

    try:
        actualizados = TelemetriaService.sincronizar_con_precios(elaboradora)
        messages.success(
            request,
            f'Sincronización completada. {actualizados} precios actualizados con tiempos de telemetría.'
        )
    except Exception as e:
        logger.error(f"Error sincronizando telemetría: {e}")
        messages.error(request, f'Error al sincronizar telemetría: {e}')

    return redirect('ledger:precios_config')


# Alias for compatibility
tarifas_list = precios_list
tarifa_detail = precio_detail


# ===========================================
# Facturas
# ===========================================

@login_required
@ledger_required
def facturas_list(request):
    """List invoices with filters."""
    from ledger.models import Factura

    elaboradora = get_user_elaboradora(request.user)

    # Get filters from query params with length limits (DoS prevention)
    estado = request.GET.get('estado', '')[:50]
    dispensadora_id = request.GET.get('dispensadora', '')[:20]
    desde = request.GET.get('desde', '')[:10]  # YYYY-MM-DD format
    hasta = request.GET.get('hasta', '')[:10]

    # Base queryset
    facturas = Factura.objects.filter(
        elaboradora=elaboradora
    ).select_related(
        'dispensadora', 'elaboradora'
    ).order_by('-fecha_emision', '-numero')

    # Apply filters
    if estado:
        facturas = facturas.filter(estado=estado)
    if dispensadora_id:
        facturas = facturas.filter(dispensadora_id=dispensadora_id)
    if desde:
        facturas = facturas.filter(fecha_emision__gte=desde)
    if hasta:
        facturas = facturas.filter(fecha_emision__lte=hasta)

    # Get dispensadoras for filter dropdown
    dispensadoras = FarmaciaDispensadora.objects.filter(
        facturas_recibidas__elaboradora=elaboradora
    ).distinct().order_by('nombre')

    context = {
        'title': 'Facturas',
        'facturas': facturas[:100],  # Limit for performance
        'dispensadoras': dispensadoras,
        'estados': Factura.Estado.choices,
        'filters': {
            'estado': estado,
            'dispensadora': dispensadora_id,
            'desde': desde,
            'hasta': hasta,
        },
    }
    return render(request, 'ledger/facturas_list.html', context)


@login_required
@ledger_required
def factura_create(request):
    """Create a new invoice (manual or from pending solicitudes)."""
    from ledger.forms import FacturaCreateForm
    from ledger.models import ConfiguracionFiscal, PrecioFormula
    from ledger.services.facturacion import FacturacionService

    elaboradora = get_user_elaboradora(request.user)

    # Check config exists
    if not ConfiguracionFiscal.objects.filter(farmacia=elaboradora).exists():
        messages.error(
            request,
            "Debe configurar los datos fiscales antes de crear facturas. "
            "Vaya a Admin > Ledger > Configuracion Fiscal."
        )
        return redirect('ledger:dashboard')

    # Check at least one tarifa exists (generic or specific)
    has_tarifa = PrecioFormula.objects.filter(farmacia=elaboradora, activo=True).exists()
    if not has_tarifa:
        messages.error(
            request,
            "Debe configurar al menos una tarifa antes de crear facturas. "
            "Vaya a Configuración > Tarifas para definir los precios."
        )
        return redirect('ledger:tarifas_list')

    service = FacturacionService(elaboradora)

    if request.method == 'POST':
        # Security: Use Django Form for validation and sanitization
        form = FacturaCreateForm(request.POST, elaboradora=elaboradora)

        if form.is_valid():
            try:
                dispensadora = form.get_dispensadora()
                solicitudes = form.get_solicitudes()
                periodo_inicio = form.cleaned_data['periodo_desde']
                periodo_fin = form.cleaned_data['periodo_hasta']

                # Create invoice
                factura = service.crear_factura(
                    dispensadora=dispensadora,
                    solicitudes=solicitudes,
                    periodo_inicio=periodo_inicio,
                    periodo_fin=periodo_fin,
                    user=request.user
                )

                messages.success(
                    request,
                    f"Factura {factura.numero_completo} creada correctamente con {len(solicitudes)} lineas."
                )
                return redirect('ledger:factura_detail', pk=factura.pk)

            except ValueError as e:
                messages.error(request, str(e))
            except Exception as e:
                messages.error(request, f"Error al crear factura: {e}")
        else:
            # Display form validation errors
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, error)

    # GET: Show wizard form
    # Get dispensadoras with pending solicitudes (finalized but not yet invoiced)
    dispensadoras_with_pending = FarmaciaDispensadora.objects.filter(
        solicitudes_enviadas__farmacia_elaboradora=elaboradora,
        solicitudes_enviadas__estado='finalizada',
        solicitudes_enviadas__lineas_factura__isnull=True,  # Not yet invoiced
    ).distinct().annotate(
        pendientes=Count('solicitudes_enviadas', filter=Q(
            solicitudes_enviadas__farmacia_elaboradora=elaboradora,
            solicitudes_enviadas__estado='finalizada',
            solicitudes_enviadas__lineas_factura__isnull=True
        ))
    ).filter(pendientes__gt=0).order_by('nombre')

    # Default period: first of current month to today
    today = date.today()
    default_desde = today.replace(day=1)
    default_hasta = today

    context = {
        'title': 'Nueva Factura',
        'dispensadoras': dispensadoras_with_pending,
        'default_desde': default_desde.isoformat(),
        'default_hasta': default_hasta.isoformat(),
    }
    return render(request, 'ledger/factura_create.html', context)


@login_required
@ledger_required
def factura_detail(request, pk):
    """View invoice details."""
    from ledger.models import Factura

    elaboradora = get_user_elaboradora(request.user)
    factura = get_object_or_404(
        Factura.objects.select_related('dispensadora', 'elaboradora'),
        pk=pk,
        elaboradora=elaboradora
    )

    context = {
        'title': f'Factura {factura.numero_completo}',
        'factura': factura,
        'lineas': factura.lineas.all().order_by('orden'),
    }
    return render(request, 'ledger/factura_detail.html', context)


@login_required
@ledger_required
@require_GET
def factura_pdf(request, pk):
    """Download invoice PDF."""
    from ledger.models import Factura
    from ledger.services.pdf import PdfService

    elaboradora = get_user_elaboradora(request.user)
    factura = get_object_or_404(Factura, pk=pk, elaboradora=elaboradora)

    # Generate PDF
    service = PdfService()
    pdf_bytes = service.generar_factura_pdf(factura)

    # Return as downloadable file with security headers
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    # Security: Sanitize filename to prevent injection
    clean_name = slugify(f"factura_{factura.numero_completo}")
    response['Content-Disposition'] = f'attachment; filename="{clean_name}.pdf"'
    response['X-Content-Type-Options'] = 'nosniff'

    return response


@login_required
@ledger_required
@require_GET
def factura_xml(request, pk):
    """Download invoice Facturae 3.2.2 XML (unsigned)."""
    from ledger.models import Factura
    from ledger.services.facturae import FacturaeService

    elaboradora = get_user_elaboradora(request.user)
    factura = get_object_or_404(Factura, pk=pk, elaboradora=elaboradora)

    # Generate XML
    service = FacturaeService()
    try:
        xml_bytes = service.generar_xml(factura)
    except ValueError as e:
        messages.error(request, f"Error al generar XML: {e}")
        return redirect('ledger:factura_detail', pk=pk)

    # Return as downloadable file with security headers
    response = HttpResponse(xml_bytes, content_type='application/xml')
    clean_name = slugify(f"factura_{factura.numero_completo}")
    response['Content-Disposition'] = f'attachment; filename="{clean_name}.xml"'
    response['X-Content-Type-Options'] = 'nosniff'

    return response


@login_required
@ledger_required
@require_GET
def factura_xml_firmado(request, pk):
    """
    Download invoice Facturae 3.2.2 XML with XAdES-EPES digital signature.

    Requires ConfiguracionFiscal with valid certificate (.p12/.pfx).
    """
    from ledger.models import Factura, ConfiguracionFiscal
    from ledger.services.facturae import FacturaeService

    elaboradora = get_user_elaboradora(request.user)
    factura = get_object_or_404(Factura, pk=pk, elaboradora=elaboradora)

    # Get fiscal configuration with certificate
    try:
        config = ConfiguracionFiscal.objects.get(farmacia=elaboradora)
    except ConfiguracionFiscal.DoesNotExist:
        messages.error(request, "Configure los datos fiscales antes de firmar facturas.")
        return redirect('ledger:factura_detail', pk=pk)

    if not config.certificado_digital:
        messages.error(
            request,
            "Debe cargar un certificado digital (.p12/.pfx) para firmar facturas. "
            "Configure el certificado en Configuracion Fiscal."
        )
        return redirect('ledger:factura_detail', pk=pk)

    # Generate and sign XML
    service = FacturaeService()
    try:
        # Generate unsigned XML first
        xml_bytes = service.generar_xml(factura)

        # Sign with XAdES
        signed_xml = service.firmar_xml(
            xml_bytes=xml_bytes,
            certificate_path=config.certificado_digital.path,
            certificate_password=config.password_certificado
        )
    except ImportError as e:
        messages.error(
            request,
            f"Error: {e}. Instale las dependencias con: pip install signxml cryptography"
        )
        return redirect('ledger:factura_detail', pk=pk)
    except ValueError as e:
        messages.error(request, f"Error al firmar XML: {e}")
        return redirect('ledger:factura_detail', pk=pk)

    # Return as downloadable file with .xsig extension for signed XML
    response = HttpResponse(signed_xml, content_type='application/xml')
    clean_name = slugify(f"factura_{factura.numero_completo}")
    response['Content-Disposition'] = f'attachment; filename="{clean_name}.xsig"'
    response['X-Content-Type-Options'] = 'nosniff'

    logger.info(
        "Signed Facturae XML downloaded for factura %s by user %s",
        factura.numero_completo, request.user.id
    )

    return response


# ===========================================
# Remesas SEPA
# ===========================================

@login_required
@ledger_required
def remesas_list(request):
    """List SEPA remittance batches."""
    from ledger.models import RemesaSEPA

    elaboradora = get_user_elaboradora(request.user)

    # Get filters from query params
    estado = request.GET.get('estado', '')
    desde = request.GET.get('desde', '')
    hasta = request.GET.get('hasta', '')

    # Base queryset
    remesas = RemesaSEPA.objects.filter(
        elaboradora=elaboradora
    ).order_by('-fecha_creacion', '-id')

    # Apply filters
    if estado:
        remesas = remesas.filter(estado=estado)
    if desde:
        remesas = remesas.filter(fecha_creacion__gte=desde)
    if hasta:
        remesas = remesas.filter(fecha_creacion__lte=hasta)

    context = {
        'title': 'Remesas SEPA',
        'remesas': remesas[:100],
        'estados': RemesaSEPA.Estado.choices,
        'filters': {
            'estado': estado,
            'desde': desde,
            'hasta': hasta,
        },
    }
    return render(request, 'ledger/remesas_list.html', context)


@login_required
@ledger_required
def remesa_create(request):
    """Create a new SEPA remittance batch from pending invoices."""
    from ledger.forms import RemesaCreateForm
    from ledger.models import Factura, ConfiguracionFiscal
    from ledger.services.sepa import SepaService

    elaboradora = get_user_elaboradora(request.user)

    # Check config exists with SEPA data
    config = ConfiguracionFiscal.objects.filter(farmacia=elaboradora).first()
    if not config:
        messages.error(
            request,
            "Debe configurar los datos fiscales antes de crear remesas. "
            "Vaya a Admin > Ledger > Configuracion Fiscal."
        )
        return redirect('ledger:dashboard')

    if not config.iban or not config.bic:
        messages.error(
            request,
            "Debe configurar IBAN y BIC en la configuracion fiscal para crear remesas SEPA."
        )
        return redirect('ledger:dashboard')

    if request.method == 'POST':
        # Security: Use Django Form for validation and sanitization
        form = RemesaCreateForm(request.POST, elaboradora=elaboradora)

        if form.is_valid():
            try:
                facturas = form.get_facturas()
                fecha_cobro_date = form.cleaned_data['fecha_cobro']

                # Create remesa
                service = SepaService(elaboradora)
                remesa = service.crear_remesa(
                    facturas=facturas,
                    fecha_cobro=fecha_cobro_date,
                    user=request.user
                )

                messages.success(
                    request,
                    f"Remesa {remesa.referencia} creada correctamente con {len(facturas)} operaciones."
                )
                return redirect('ledger:remesa_detail', pk=remesa.pk)

            except ValueError as e:
                messages.error(request, str(e))
            except Exception as e:
                messages.error(request, f"Error al crear remesa: {e}")
        else:
            # Display form validation errors
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, error)

    # GET: Show wizard form
    # Get invoices pending collection
    facturas_pendientes = Factura.objects.filter(
        elaboradora=elaboradora,
        estado__in=[Factura.Estado.EMITIDA, Factura.Estado.ENVIADA]
    ).select_related('dispensadora').order_by('-fecha_emision')

    # Default fecha_cobro: 5 business days from now
    today = date.today()
    default_fecha_cobro = today + timedelta(days=7)

    context = {
        'title': 'Nueva Remesa SEPA',
        'facturas': facturas_pendientes,
        'default_fecha_cobro': default_fecha_cobro.isoformat(),
    }
    return render(request, 'ledger/remesa_create.html', context)


@login_required
@ledger_required
def remesa_detail(request, pk):
    """View remittance batch details."""
    from ledger.models import RemesaSEPA

    elaboradora = get_user_elaboradora(request.user)
    remesa = get_object_or_404(
        RemesaSEPA.objects.prefetch_related('operaciones__factura', 'operaciones__dispensadora'),
        pk=pk,
        elaboradora=elaboradora
    )

    context = {
        'title': f'Remesa {remesa.referencia}',
        'remesa': remesa,
        'operaciones': remesa.operaciones.all().order_by('id'),
    }
    return render(request, 'ledger/remesa_detail.html', context)


@login_required
@ledger_required
@require_GET
def remesa_xml(request, pk):
    """Download SEPA pain.008 XML."""
    from ledger.models import RemesaSEPA
    from ledger.services.sepa import SepaService

    elaboradora = get_user_elaboradora(request.user)
    remesa = get_object_or_404(RemesaSEPA, pk=pk, elaboradora=elaboradora)

    # Generate XML
    service = SepaService(elaboradora)
    try:
        xml_bytes = service.generar_xml(remesa)
    except ValueError as e:
        messages.error(request, f"Error al generar XML: {e}")
        return redirect('ledger:remesa_detail', pk=pk)

    # Return as downloadable file with security headers
    response = HttpResponse(xml_bytes, content_type='application/xml')
    clean_name = slugify(f"remesa_{remesa.referencia}")
    response['Content-Disposition'] = f'attachment; filename="{clean_name}.xml"'
    response['X-Content-Type-Options'] = 'nosniff'

    return response


@login_required
@ledger_required
@require_GET
def remesa_pdf(request, pk):
    """Download SEPA remesa PDF summary."""
    from ledger.models import RemesaSEPA
    from ledger.services.pdf import PdfService

    elaboradora = get_user_elaboradora(request.user)
    remesa = get_object_or_404(RemesaSEPA, pk=pk, elaboradora=elaboradora)

    # Generate PDF
    service = PdfService()
    pdf_bytes = service.generar_remesa_pdf(remesa)

    # Return as downloadable file with security headers
    response = HttpResponse(pdf_bytes, content_type='application/pdf')
    clean_name = slugify(f"remesa_{remesa.referencia}")
    response['Content-Disposition'] = f'attachment; filename="{clean_name}.pdf"'
    response['X-Content-Type-Options'] = 'nosniff'

    return response


# ===========================================
# API Endpoints
# ===========================================

@login_required
@ledger_required
@require_POST
def api_generar_factura(request):
    """
    API endpoint to generate invoice from selected solicitudes.

    POST params:
    - solicitud_ids: List of solicitud IDs to include
    - farmacia_dispensadora_id: Target dispensadora
    - periodo_desde: Start date (YYYY-MM-DD) - optional
    - periodo_hasta: End date (YYYY-MM-DD) - optional

    Returns:
    - JSON with factura_id on success
    - JSON with error on failure
    """
    from solicitudes.models import SolicitudFormula
    from ledger.services.facturacion import FacturacionService

    elaboradora = get_user_elaboradora(request.user)
    if not elaboradora:
        return JsonResponse({'error': 'Sin acceso a elaboradora'}, status=403)

    try:
        solicitud_ids = request.POST.getlist('solicitud_ids')
        dispensadora_id = request.POST.get('farmacia_dispensadora_id')
        periodo_desde = request.POST.get('periodo_desde')
        periodo_hasta = request.POST.get('periodo_hasta')

        if not solicitud_ids or not dispensadora_id:
            return JsonResponse({'error': 'Faltan parametros requeridos'}, status=400)

        # Get dispensadora
        try:
            dispensadora = FarmaciaDispensadora.objects.get(pk=dispensadora_id)
        except FarmaciaDispensadora.DoesNotExist:
            return JsonResponse({'error': 'Dispensadora no encontrada'}, status=400)

        # Get solicitudes
        solicitudes = list(SolicitudFormula.objects.filter(
            id__in=solicitud_ids,
            farmacia_elaboradora=elaboradora,
            farmacia_dispensadora=dispensadora,
            estado='finalizada'
        ))

        if not solicitudes:
            return JsonResponse({'error': 'No hay solicitudes validas para facturar'}, status=400)

        # Parse dates with defaults and validation
        try:
            periodo_inicio = date.fromisoformat(periodo_desde) if periodo_desde else date.today().replace(day=1)
            periodo_fin = date.fromisoformat(periodo_hasta) if periodo_hasta else date.today()
        except ValueError:
            return JsonResponse({'error': 'Formato de fecha invalido. Use YYYY-MM-DD'}, status=400)

        # Use existing service
        service = FacturacionService(elaboradora)
        factura = service.crear_factura(
            dispensadora=dispensadora,
            solicitudes=solicitudes,
            periodo_inicio=periodo_inicio,
            periodo_fin=periodo_fin,
            user=request.user
        )

        logger.info(
            "Factura %s created by user %s for elaboradora %s",
            factura.numero_completo, request.user.id, elaboradora.id
        )
        return JsonResponse({
            'success': True,
            'factura_id': str(factura.id),
            'numero': factura.numero_completo
        })
    except ValueError as e:
        # Business logic errors are safe to display
        return JsonResponse({'error': str(e)}, status=400)
    except Exception as e:
        # Log internal errors but don't expose details to client
        logger.error("Error creating factura: %s", e, exc_info=True)
        return JsonResponse({'error': 'Error al procesar la solicitud'}, status=500)


@login_required
@ledger_required
@require_POST
def api_generar_remesa(request):
    """
    API endpoint to generate SEPA remittance from selected invoices.

    POST params:
    - factura_ids: List of factura IDs to include
    - fecha_cobro: Requested collection date (YYYY-MM-DD)

    Returns:
    - JSON with remesa_id on success
    - JSON with error on failure
    """
    from ledger.models import Factura
    from ledger.services.sepa import SepaService

    elaboradora = get_user_elaboradora(request.user)
    if not elaboradora:
        return JsonResponse({'error': 'Sin acceso a elaboradora'}, status=403)

    try:
        factura_ids = request.POST.getlist('factura_ids')
        fecha_cobro = request.POST.get('fecha_cobro')

        if not factura_ids:
            return JsonResponse({'error': 'Seleccione al menos una factura'}, status=400)

        # Get valid invoices
        facturas = list(Factura.objects.filter(
            id__in=factura_ids,
            elaboradora=elaboradora,
            estado__in=[Factura.Estado.EMITIDA, Factura.Estado.ENVIADA]
        ))

        if not facturas:
            return JsonResponse({'error': 'No hay facturas validas para la remesa'}, status=400)

        # Parse date if provided, otherwise use default (7 days from now)
        fecha_cobro_date = date.fromisoformat(fecha_cobro) if fecha_cobro else date.today() + timedelta(days=7)

        # Use existing service
        service = SepaService(elaboradora)
        remesa = service.crear_remesa(
            facturas=facturas,
            fecha_cobro=fecha_cobro_date,
            user=request.user
        )

        logger.info(
            "Remesa %s created by user %s for elaboradora %s",
            remesa.referencia, request.user.id, elaboradora.id
        )
        return JsonResponse({
            'success': True,
            'remesa_id': str(remesa.id),
            'referencia': remesa.referencia
        })
    except ValueError as e:
        # Business logic errors are safe to display
        return JsonResponse({'error': str(e)}, status=400)
    except Exception as e:
        # Log internal errors but don't expose details to client
        logger.error("Error creating remesa: %s", e, exc_info=True)
        return JsonResponse({'error': 'Error al procesar la solicitud'}, status=500)


@login_required
@ledger_required
@require_GET
def api_solicitudes_pendientes(request):
    """
    API endpoint to get pending solicitudes for a dispensadora.

    GET params:
    - dispensadora_id: Dispensadora ID
    - desde: Start date (YYYY-MM-DD)
    - hasta: End date (YYYY-MM-DD)

    Returns JSON array of solicitudes.
    """
    from ledger.services.facturacion import FacturacionService
    from solicitudes.models import SolicitudFormula

    elaboradora = get_user_elaboradora(request.user)
    if not elaboradora:
        return JsonResponse({'error': 'No elaboradora found'}, status=400)

    dispensadora_id = request.GET.get('dispensadora_id')
    desde = request.GET.get('desde')
    hasta = request.GET.get('hasta')

    try:
        dispensadora = FarmaciaDispensadora.objects.get(pk=dispensadora_id) if dispensadora_id else None
        desde_date = date.fromisoformat(desde) if desde else None
        hasta_date = date.fromisoformat(hasta) if hasta else None
    except (ValueError, FarmaciaDispensadora.DoesNotExist):
        return JsonResponse({'error': 'Invalid parameters'}, status=400)

    # Security: Verify dispensadora has business relationship with elaboradora
    if dispensadora:
        has_relationship = SolicitudFormula.objects.filter(
            farmacia_elaboradora=elaboradora,
            farmacia_dispensadora=dispensadora
        ).exists()
        if not has_relationship:
            # Log potential unauthorized access attempt
            logger.warning(
                "Unauthorized API access: user %s (elaboradora %s) attempted to "
                "query dispensadora %s without business relationship",
                request.user.id, elaboradora.id, dispensadora.id
            )
            return JsonResponse({
                'error': 'No tiene relación comercial con esta dispensadora.'
            }, status=403)

    service = FacturacionService(elaboradora)
    solicitudes = service.get_solicitudes_pendientes_facturar(
        dispensadora=dispensadora,
        desde=desde_date,
        hasta=hasta_date
    )

    data = [{
        'id': s.id,
        'fecha': s.fecha_hora.strftime('%d/%m/%Y'),
        'paciente': f"{s.paciente.nombre} {s.paciente.apellidos}" if s.paciente else '-',
        'formula': s.formula.nombre if s.formula else '-',
        'numero_entrada': f"{s.numero_entrada}/{s.orden_entrada}",
    } for s in solicitudes[:500]]  # Limit for safety

    return JsonResponse({'solicitudes': data, 'total': solicitudes.count()})


# ===========================================
# AEAT VERI*FACTU Panel
# ===========================================

@login_required
@ledger_required
def aeat_panel(request):
    """
    AEAT VERI*FACTU control panel.

    Shows:
    - Invoices pending submission
    - Recent submissions and their status
    - Submission batches
    - Configuration status
    """
    from ledger.models import Factura, ConfiguracionFiscal, EnvioAEAT, LoteEnvioAEAT

    elaboradora = get_user_elaboradora(request.user)

    # Check configuration
    config = ConfiguracionFiscal.objects.filter(farmacia=elaboradora).first()
    config_valid = False
    config_errors = []

    if config:
        from ledger.services.aeat import AEATService
        service = AEATService(config)
        config_errors = service.validar_configuracion()
        config_valid = len(config_errors) == 0

    # Get invoices pending AEAT submission
    facturas_pendientes = Factura.objects.filter(
        elaboradora=elaboradora,
        estado__in=[Factura.Estado.EMITIDA, Factura.Estado.ENVIADA],
        enviada_aeat=False
    ).order_by('-fecha_emision')[:50]

    # Get recent submissions
    envios_recientes = EnvioAEAT.objects.filter(
        factura__elaboradora=elaboradora
    ).select_related('factura').order_by('-created_at')[:20]

    # Get recent batches
    lotes_recientes = LoteEnvioAEAT.objects.filter(
        elaboradora=elaboradora
    ).order_by('-created_at')[:10]

    # Stats
    stats = {
        'pendientes': facturas_pendientes.count(),
        'enviadas_ok': EnvioAEAT.objects.filter(
            factura__elaboradora=elaboradora,
            estado=EnvioAEAT.Estado.CORRECTO
        ).count(),
        'enviadas_error': EnvioAEAT.objects.filter(
            factura__elaboradora=elaboradora,
            estado=EnvioAEAT.Estado.ERROR
        ).count(),
    }

    context = {
        'title': 'Panel VERI*FACTU',
        'config': config,
        'config_valid': config_valid,
        'config_errors': config_errors,
        'facturas_pendientes': facturas_pendientes,
        'envios_recientes': envios_recientes,
        'lotes_recientes': lotes_recientes,
        'stats': stats,
    }
    return render(request, 'ledger/aeat_panel.html', context)


@login_required
@ledger_required
def aeat_toggle_verifactu(request):
    """
    Toggle VERI*FACTU mode for the elaboradora.

    GET: Confirm toggle
    POST: Perform toggle
    """
    from ledger.models import ConfiguracionFiscal

    elaboradora = get_user_elaboradora(request.user)

    config = ConfiguracionFiscal.objects.filter(farmacia=elaboradora).first()
    if not config:
        messages.error(request, "Configure los datos fiscales antes de cambiar el modo VERI*FACTU.")
        return redirect('ledger:aeat_panel')

    if request.method == 'POST':
        # Toggle the mode
        config.verifactu_habilitado = not config.verifactu_habilitado
        config.save(update_fields=['verifactu_habilitado'])

        if config.verifactu_habilitado:
            messages.success(
                request,
                "VERI*FACTU habilitado. Las nuevas facturas se enviaran a AEAT."
            )
        else:
            messages.warning(
                request,
                "VERI*FACTU deshabilitado. Las facturas mostraran 'Factura no verificable' y NO se enviaran a AEAT."
            )

        logger.info(
            "VERI*FACTU mode toggled to %s by user %s for elaboradora %s",
            config.verifactu_habilitado, request.user.id, elaboradora.id
        )

        return redirect('ledger:aeat_panel')

    # GET: Show confirmation page
    context = {
        'title': 'Cambiar modo VERI*FACTU',
        'config': config,
        'current_mode': 'habilitado' if config.verifactu_habilitado else 'deshabilitado',
        'new_mode': 'deshabilitado' if config.verifactu_habilitado else 'habilitado',
    }
    return render(request, 'ledger/aeat_toggle_verifactu.html', context)


@login_required
@ledger_required
@require_POST
def aeat_enviar_factura(request, pk):
    """Send a single invoice to AEAT."""
    from django.utils import timezone
    from ledger.models import Factura, ConfiguracionFiscal, EnvioAEAT
    from ledger.services.aeat import AEATService

    elaboradora = get_user_elaboradora(request.user)
    factura = get_object_or_404(Factura, pk=pk, elaboradora=elaboradora)

    # Check configuration
    config = ConfiguracionFiscal.objects.filter(farmacia=elaboradora).first()
    if not config:
        messages.error(request, "Configure los datos fiscales antes de enviar a AEAT.")
        return redirect('ledger:aeat_panel')

    # Get environment from POST or default to simulation
    entorno = request.POST.get('entorno', 'simulation')
    if entorno not in ['simulation', 'testing', 'production']:
        entorno = 'simulation'

    # Create submission record
    envio = EnvioAEAT.objects.create(
        factura=factura,
        tipo_envio=EnvioAEAT.TipoEnvio.ALTA,
        estado=EnvioAEAT.Estado.ENVIANDO,
        entorno=entorno,
        enviado_por=request.user
    )

    try:
        service = AEATService(config, environment=entorno)
        response = service.enviar_factura(factura)

        # Update submission record
        envio.estado = EnvioAEAT.Estado.CORRECTO if response.success else EnvioAEAT.Estado.ERROR
        envio.csv_aeat = response.csv or ''
        envio.estado_aeat = response.estado or ''
        envio.errores_json = response.errores
        envio.respuesta_raw = str(response.raw_response) if response.raw_response else ''
        envio.intentos = 1
        envio.enviado_at = timezone.now()
        envio.save()

        # Update factura if successful
        if response.success:
            factura.enviada_aeat = True
            factura.fecha_envio_aeat = timezone.now()
            factura.csv_aeat = response.csv or ''
            factura.save(update_fields=['enviada_aeat', 'fecha_envio_aeat', 'csv_aeat'])
            messages.success(
                request,
                f"Factura {factura.numero_completo} enviada a AEAT correctamente. "
                f"CSV: {response.csv}"
            )
        else:
            error_msg = ', '.join([e.get('descripcion', 'Error') for e in (response.errores or [])])
            messages.error(
                request,
                f"Error al enviar factura a AEAT: {error_msg}"
            )

    except Exception as e:
        logger.exception("Error sending invoice %s to AEAT: %s", factura.numero_completo, e)
        envio.estado = EnvioAEAT.Estado.ERROR
        envio.errores_json = [{'codigo': 'LOCAL', 'descripcion': str(e)}]
        envio.intentos = 1
        envio.save()
        messages.error(request, f"Error al conectar con AEAT: {e}")

    return redirect('ledger:aeat_panel')


@login_required
@ledger_required
@require_POST
def aeat_enviar_lote(request):
    """Send a batch of invoices to AEAT."""
    from django.utils import timezone
    import uuid
    from ledger.models import Factura, ConfiguracionFiscal, EnvioAEAT, LoteEnvioAEAT
    from ledger.services.aeat import AEATService

    elaboradora = get_user_elaboradora(request.user)

    # Get selected invoices
    factura_ids = request.POST.getlist('factura_ids')
    if not factura_ids:
        messages.error(request, "Seleccione al menos una factura para enviar.")
        return redirect('ledger:aeat_panel')

    # Check configuration
    config = ConfiguracionFiscal.objects.filter(farmacia=elaboradora).first()
    if not config:
        messages.error(request, "Configure los datos fiscales antes de enviar a AEAT.")
        return redirect('ledger:aeat_panel')

    # Get environment
    entorno = request.POST.get('entorno', 'simulation')
    if entorno not in ['simulation', 'testing', 'production']:
        entorno = 'simulation'

    # Get invoices
    facturas = Factura.objects.filter(
        pk__in=factura_ids,
        elaboradora=elaboradora,
        enviada_aeat=False
    )

    if not facturas.exists():
        messages.error(request, "No hay facturas válidas para enviar.")
        return redirect('ledger:aeat_panel')

    # Create batch record
    lote = LoteEnvioAEAT.objects.create(
        elaboradora=elaboradora,
        referencia=f"LOTE-{uuid.uuid4().hex[:8].upper()}",
        descripcion=f"Lote de {facturas.count()} facturas",
        estado=LoteEnvioAEAT.Estado.ENVIANDO,
        total_facturas=facturas.count(),
        entorno=entorno,
        created_by=request.user
    )

    try:
        service = AEATService(config, environment=entorno)
        facturas_list = list(facturas)

        # Send batch
        response = service.enviar_facturas_lote(facturas_list)

        # Process results
        if response.success:
            lote.facturas_correctas = len(facturas_list)
            lote.estado = LoteEnvioAEAT.Estado.COMPLETADO
        else:
            lote.facturas_error = len(facturas_list)
            lote.estado = LoteEnvioAEAT.Estado.ERROR

        lote.completado_at = timezone.now()
        lote.save()

        # Create individual submission records
        for factura in facturas_list:
            envio = EnvioAEAT.objects.create(
                factura=factura,
                tipo_envio=EnvioAEAT.TipoEnvio.ALTA,
                estado=EnvioAEAT.Estado.CORRECTO if response.success else EnvioAEAT.Estado.ERROR,
                csv_aeat=response.csv.split(',')[0] if response.csv else '',
                estado_aeat=response.estado or '',
                errores_json=response.errores,
                entorno=entorno,
                intentos=1,
                enviado_at=timezone.now(),
                enviado_por=request.user
            )

            if response.success:
                factura.enviada_aeat = True
                factura.fecha_envio_aeat = timezone.now()
                factura.save(update_fields=['enviada_aeat', 'fecha_envio_aeat'])

        if response.success:
            messages.success(
                request,
                f"Lote {lote.referencia} enviado correctamente: "
                f"{lote.facturas_correctas} facturas procesadas."
            )
        else:
            error_msg = ', '.join([e.get('descripcion', 'Error') for e in (response.errores or [])])
            messages.error(
                request,
                f"Error en lote {lote.referencia}: {error_msg}"
            )

    except Exception as e:
        logger.exception("Error sending batch to AEAT: %s", e)
        lote.estado = LoteEnvioAEAT.Estado.ERROR
        lote.completado_at = timezone.now()
        lote.save()
        messages.error(request, f"Error al conectar con AEAT: {e}")

    return redirect('ledger:aeat_panel')


@login_required
@ledger_required
def aeat_consultar_factura(request, pk):
    """Query invoice status from AEAT."""
    from ledger.models import Factura, ConfiguracionFiscal
    from ledger.services.aeat import AEATService

    elaboradora = get_user_elaboradora(request.user)
    factura = get_object_or_404(Factura, pk=pk, elaboradora=elaboradora)

    config = ConfiguracionFiscal.objects.filter(farmacia=elaboradora).first()
    if not config:
        messages.error(request, "Configure los datos fiscales antes de consultar en AEAT.")
        return redirect('ledger:aeat_panel')

    entorno = request.GET.get('entorno', 'simulation')
    if entorno not in ['simulation', 'testing', 'production']:
        entorno = 'simulation'

    try:
        service = AEATService(config, environment=entorno)
        response = service.consultar_factura(factura)

        if response.success:
            messages.success(
                request,
                f"Factura {factura.numero_completo} - Estado AEAT: {response.estado}"
            )
        else:
            error_msg = ', '.join([e.get('descripcion', 'Error') for e in (response.errores or [])])
            messages.warning(request, f"Respuesta AEAT: {error_msg}")

    except Exception as e:
        logger.exception("Error querying invoice %s from AEAT: %s", factura.numero_completo, e)
        messages.error(request, f"Error al consultar AEAT: {e}")

    return redirect('ledger:aeat_panel')


@login_required
@ledger_required
def aeat_lotes_list(request):
    """List all AEAT submission batches."""
    from ledger.models import LoteEnvioAEAT

    elaboradora = get_user_elaboradora(request.user)

    lotes = LoteEnvioAEAT.objects.filter(
        elaboradora=elaboradora
    ).order_by('-created_at')

    context = {
        'title': 'Lotes de Envío AEAT',
        'lotes': lotes,
    }
    return render(request, 'ledger/aeat_lotes_list.html', context)


@login_required
@ledger_required
def aeat_lote_detail(request, pk):
    """View batch submission details."""
    from ledger.models import LoteEnvioAEAT, EnvioAEAT

    elaboradora = get_user_elaboradora(request.user)
    lote = get_object_or_404(LoteEnvioAEAT, pk=pk, elaboradora=elaboradora)

    # Get submissions for this batch (by timestamp range)
    envios = EnvioAEAT.objects.filter(
        factura__elaboradora=elaboradora,
        created_at__gte=lote.created_at,
        created_at__lte=lote.completado_at or lote.updated_at
    ).select_related('factura').order_by('-created_at')

    context = {
        'title': f'Lote {lote.referencia}',
        'lote': lote,
        'envios': envios,
    }
    return render(request, 'ledger/aeat_lote_detail.html', context)


# ===========================================
# AEAT API Endpoints
# ===========================================

@login_required
@ledger_required
@require_POST
def api_aeat_enviar(request):
    """
    API endpoint to send invoice(s) to AEAT.

    POST params:
    - factura_ids: List of factura IDs
    - entorno: 'simulation', 'testing', or 'production'

    Returns JSON response with results.
    """
    from django.utils import timezone
    from ledger.models import Factura, ConfiguracionFiscal, EnvioAEAT
    from ledger.services.aeat import AEATService

    elaboradora = get_user_elaboradora(request.user)
    if not elaboradora:
        return JsonResponse({'error': 'Sin acceso a elaboradora'}, status=403)

    config = ConfiguracionFiscal.objects.filter(farmacia=elaboradora).first()
    if not config:
        return JsonResponse({'error': 'Configuración fiscal no encontrada'}, status=400)

    try:
        data = json.loads(request.body) if request.content_type == 'application/json' else request.POST
        factura_ids = data.getlist('factura_ids') if hasattr(data, 'getlist') else data.get('factura_ids', [])
        entorno = data.get('entorno', 'simulation')

        if not factura_ids:
            return JsonResponse({'error': 'Seleccione al menos una factura'}, status=400)

        if entorno not in ['simulation', 'testing', 'production']:
            entorno = 'simulation'

        facturas = Factura.objects.filter(
            pk__in=factura_ids,
            elaboradora=elaboradora
        )

        if not facturas.exists():
            return JsonResponse({'error': 'No se encontraron facturas válidas'}, status=400)

        service = AEATService(config, environment=entorno)
        results = []

        for factura in facturas:
            response = service.enviar_factura(factura)

            # Create submission record
            EnvioAEAT.objects.create(
                factura=factura,
                tipo_envio=EnvioAEAT.TipoEnvio.ALTA,
                estado=EnvioAEAT.Estado.CORRECTO if response.success else EnvioAEAT.Estado.ERROR,
                csv_aeat=response.csv or '',
                estado_aeat=response.estado or '',
                errores_json=response.errores,
                entorno=entorno,
                intentos=1,
                enviado_at=timezone.now(),
                enviado_por=request.user
            )

            if response.success:
                factura.enviada_aeat = True
                factura.fecha_envio_aeat = timezone.now()
                factura.csv_aeat = response.csv or ''
                factura.save(update_fields=['enviada_aeat', 'fecha_envio_aeat', 'csv_aeat'])

            results.append({
                'factura_id': factura.id,
                'numero': factura.numero_completo,
                'success': response.success,
                'csv': response.csv,
                'estado': response.estado,
                'errores': response.errores,
            })

        return JsonResponse({
            'success': True,
            'results': results,
            'total': len(results),
            'correctos': sum(1 for r in results if r['success']),
            'errores': sum(1 for r in results if not r['success']),
        })

    except json.JSONDecodeError:
        return JsonResponse({'error': 'JSON inválido'}, status=400)
    except Exception as e:
        logger.exception("Error in API AEAT enviar: %s", e)
        return JsonResponse({'error': 'Error interno'}, status=500)


@login_required
@ledger_required
@require_POST
def api_factura_cambiar_estado(request, pk):
    """
    API endpoint to change invoice status.

    POST params:
    - nuevo_estado: New status (emitida, enviada, cobrada, anulada)

    Returns redirect to factura detail on success.
    """
    from ledger.models import Factura

    elaboradora = get_user_elaboradora(request.user)
    factura = get_object_or_404(Factura, pk=pk, elaboradora=elaboradora)

    nuevo_estado = request.POST.get('nuevo_estado', '')

    # Validate state transitions
    valid_transitions = {
        Factura.Estado.BORRADOR: [Factura.Estado.EMITIDA, Factura.Estado.ANULADA],
        Factura.Estado.EMITIDA: [Factura.Estado.ENVIADA, Factura.Estado.COBRADA, Factura.Estado.ANULADA],
        Factura.Estado.ENVIADA: [Factura.Estado.COBRADA, Factura.Estado.ANULADA],
        Factura.Estado.COBRADA: [],  # Final state
        Factura.Estado.ANULADA: [],  # Final state
    }

    allowed = valid_transitions.get(factura.estado, [])
    if nuevo_estado not in allowed:
        messages.error(
            request,
            f"No se puede cambiar de '{factura.get_estado_display()}' a '{nuevo_estado}'"
        )
        return redirect('ledger:factura_detail', pk=pk)

    # Perform the transition
    old_estado = factura.estado
    factura.estado = nuevo_estado
    factura.save(update_fields=['estado', 'updated_at'])

    # Log the change
    logger.info(
        "Factura %s changed from %s to %s by user %s",
        factura.numero_completo, old_estado, nuevo_estado, request.user.id
    )

    messages.success(
        request,
        f"Factura {factura.numero_completo} cambiada a '{factura.get_estado_display()}'"
    )
    return redirect('ledger:factura_detail', pk=pk)


@login_required
@ledger_required
@require_GET
def api_aeat_estado(request):
    """
    API endpoint to get AEAT submission status for invoices.

    GET params:
    - factura_ids: Comma-separated factura IDs (optional)

    Returns JSON with submission status.
    """
    from ledger.models import EnvioAEAT

    elaboradora = get_user_elaboradora(request.user)
    if not elaboradora:
        return JsonResponse({'error': 'Sin acceso a elaboradora'}, status=403)

    factura_ids = request.GET.get('factura_ids', '').split(',')
    factura_ids = [id.strip() for id in factura_ids if id.strip()]

    query = EnvioAEAT.objects.filter(
        factura__elaboradora=elaboradora
    ).select_related('factura')

    if factura_ids:
        query = query.filter(factura_id__in=factura_ids)

    envios = query.order_by('-created_at')[:100]

    data = [{
        'factura_id': e.factura_id,
        'numero': e.factura.numero_completo,
        'estado': e.estado,
        'csv': e.csv_aeat,
        'entorno': e.entorno,
        'enviado_at': e.enviado_at.isoformat() if e.enviado_at else None,
        'errores': e.errores_json,
    } for e in envios]

    return JsonResponse({'envios': data, 'total': len(data)})


# ===========================================
# Bank Return Processing
# ===========================================

@login_required
@ledger_required
def bank_return_upload(request):
    """
    Upload and process bank return files (pain.002, camt.054).

    These files are provided by banks after processing SEPA direct debits
    and contain rejection information.
    """
    from ledger.services.bank_return import BankReturnService

    elaboradora = get_user_elaboradora(request.user)

    if request.method == 'POST':
        if 'return_file' not in request.FILES:
            messages.error(request, "Seleccione un archivo XML para subir.")
            return redirect('ledger:bank_return_upload')

        uploaded_file = request.FILES['return_file']

        # Validate file size (max 5MB)
        if uploaded_file.size > 5 * 1024 * 1024:
            messages.error(request, "El archivo es demasiado grande (máximo 5MB).")
            return redirect('ledger:bank_return_upload')

        # Validate file type
        if not uploaded_file.name.lower().endswith('.xml'):
            messages.error(request, "El archivo debe ser XML.")
            return redirect('ledger:bank_return_upload')

        try:
            # Read file content
            xml_content = uploaded_file.read()

            # Parse and process
            service = BankReturnService(elaboradora)
            rejections = service.parse(xml_content)

            if not rejections:
                messages.info(
                    request,
                    "El archivo se procesó correctamente pero no contiene rechazos."
                )
                return redirect('ledger:bank_return_upload')

            # Process the rejections
            stats = service.process_rejections(rejections)

            # Build result message
            if stats['updated'] > 0:
                messages.success(
                    request,
                    f"Archivo procesado: {stats['updated']} rechazo(s) registrado(s)."
                )
            if stats['not_found'] > 0:
                messages.warning(
                    request,
                    f"{stats['not_found']} operación(es) no encontrada(s) en el sistema."
                )
            if stats['errors']:
                for error in stats['errors'][:3]:  # Show max 3 errors
                    messages.warning(request, error)

            logger.info(
                "Bank return file processed by user %s: %d rejections, %d updated",
                request.user.id, stats['total'], stats['updated']
            )

            return redirect('ledger:rejection_history')

        except ValueError as e:
            messages.error(request, str(e))
        except Exception as e:
            logger.exception("Error processing bank return file: %s", e)
            messages.error(request, f"Error al procesar el archivo: {e}")

        return redirect('ledger:bank_return_upload')

    context = {
        'title': 'Subir Archivo de Retorno Bancario',
    }
    return render(request, 'ledger/bank_return_upload.html', context)


@login_required
@ledger_required
def rejection_history(request):
    """
    View history of SEPA rejections.

    Shows all operaciones with motivo_rechazo set.
    """
    from ledger.models import OperacionRemesa
    from ledger.services.bank_return import REJECTION_CODES

    elaboradora = get_user_elaboradora(request.user)

    # Get filters
    codigo = request.GET.get('codigo', '')
    desde = request.GET.get('desde', '')
    hasta = request.GET.get('hasta', '')

    # Query rejected operations
    rechazos = OperacionRemesa.objects.filter(
        remesa__elaboradora=elaboradora,
        motivo_rechazo__isnull=False
    ).exclude(
        motivo_rechazo=''
    ).select_related(
        'factura', 'remesa'
    ).order_by('-remesa__fecha_creacion')

    # Apply filters
    if codigo:
        rechazos = rechazos.filter(motivo_rechazo__startswith=codigo)
    if desde:
        rechazos = rechazos.filter(remesa__fecha_creacion__gte=desde)
    if hasta:
        rechazos = rechazos.filter(remesa__fecha_creacion__lte=hasta)

    context = {
        'title': 'Historial de Rechazos SEPA',
        'rechazos': rechazos[:100],
        'rejection_codes': REJECTION_CODES,
        'filters': {
            'codigo': codigo,
            'desde': desde,
            'hasta': hasta,
        },
    }
    return render(request, 'ledger/rejection_history.html', context)
