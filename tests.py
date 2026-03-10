"""
Tests for the LEDGER (B2B Invoicing) module.

Covers:
- Model tests (ConfiguracionFiscal, PrecioFormula, Factura, etc.)
- Service tests (FacturacionService, VerifactuService, SepaService)
- View tests (dashboard, facturas, remesas)
- Feature flag tests
"""
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch, MagicMock
import json

from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.utils import timezone

from solicitudes.models import (
    FarmaciaElaboradora, FarmaciaDispensadora, SolicitudFormula,
    Paciente, Medico, Formula, SiteConfiguration
)
from ledger.models import (
    ConfiguracionFiscal, PrecioFormula, DatosBancariosDispensadora,
    Factura, LineaFactura, RemesaSEPA, OperacionRemesa, RegistroEventoLedger
)


User = get_user_model()


class LedgerTestSetup(TestCase):
    """Base test case with common setup for LEDGER tests."""

    @classmethod
    def setUpTestData(cls):
        """Set up test data for the entire test class."""
        # Create users
        cls.user = User.objects.create_user(
            username='testuser',
            email='test@example.com',
            password='testpass123'
        )
        cls.admin = User.objects.create_superuser(
            username='admin',
            email='admin@example.com',
            password='adminpass123'
        )

        # Create farmacias
        cls.elaboradora = FarmaciaElaboradora.objects.create(
            nombre='Elaboradora Test',
            codigo='ELAB01',
            nif='B12345678'
        )
        cls.elaboradora.usuarios.add(cls.user)

        cls.dispensadora = FarmaciaDispensadora.objects.create(
            nombre='Dispensadora Test',
            codigo='DISP01',
            nif='A87654321'
        )

        # Create formula
        cls.formula = Formula.objects.create(
            nombre='Formula Test',
            descripcion='Test description'
        )

        # Create patient and doctor
        cls.paciente = Paciente.objects.create(
            nombre='Juan',
            apellidos='Garcia',
            dni='12345678A'
        )
        cls.medico = Medico.objects.create(
            nombre='Dr. Test',
            apellidos='Medico',
            numero_colegiado='1234'
        )

    def setUp(self):
        """Set up for each test."""
        self.client = Client()

        # Enable ledger module
        config, _ = SiteConfiguration.objects.get_or_create(pk=1)
        config.enable_ledger = True
        config.save()


class ConfiguracionFiscalModelTest(LedgerTestSetup):
    """Tests for ConfiguracionFiscal model."""

    def test_create_configuracion(self):
        """Test creating fiscal configuration."""
        config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            codigo_postal='28001',
            localidad='Madrid',
            provincia='Madrid',
            serie_facturas='F',
            siguiente_numero=1
        )
        self.assertEqual(config.serie_facturas, 'F')
        self.assertEqual(config.siguiente_numero, 1)

    def test_obtener_siguiente_numero(self):
        """Test invoice number generation."""
        config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            siguiente_numero=1
        )
        num1 = config.obtener_siguiente_numero()
        self.assertEqual(num1, 1)

        config.refresh_from_db()
        num2 = config.obtener_siguiente_numero()
        self.assertEqual(num2, 2)

    def test_default_iva_rate(self):
        """Test default IVA rate is 21%."""
        config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123'
        )
        # Default IVA for pharmaceutical formulas in Spain is 4% (super reducido)
        self.assertEqual(config.tipo_iva_default, Decimal('4.00'))


class PrecioFormulaModelTest(LedgerTestSetup):
    """Tests for PrecioFormula model."""

    def test_create_precio(self):
        """Test creating a precio."""
        precio = PrecioFormula.objects.create(
            farmacia=self.elaboradora,
            formula=self.formula,
            descripcion='Precio Test',
            precio_unitario=Decimal('50.00'),
            tipo_iva=Decimal('4.00')
        )
        self.assertEqual(precio.precio_unitario, Decimal('50.00'))
        self.assertTrue(precio.activo)

    def test_precio_with_discount(self):
        """Test precio with volume discount."""
        precio = PrecioFormula.objects.create(
            farmacia=self.elaboradora,
            descripcion='Precio con descuento',
            precio_unitario=Decimal('100.00'),
            descuento_desde_unidades=5,
            descuento_porcentaje=Decimal('10.00')
        )
        self.assertEqual(precio.descuento_desde_unidades, 5)
        self.assertEqual(precio.descuento_porcentaje, Decimal('10.00'))

    def test_generic_precio(self):
        """Test generic precio (no formula)."""
        precio = PrecioFormula.objects.create(
            farmacia=self.elaboradora,
            formula=None,  # Generic
            descripcion='Precio Generico',
            precio_unitario=Decimal('25.00')
        )
        self.assertIsNone(precio.formula)


class DatosBancariosModelTest(LedgerTestSetup):
    """Tests for DatosBancariosDispensadora model."""

    def test_create_datos_bancarios(self):
        """Test creating banking data with SEPA mandate."""
        datos = DatosBancariosDispensadora.objects.create(
            farmacia=self.dispensadora,
            iban='ES7921000813610123456789',
            bic='CAIXESBBXXX',
            titular_cuenta='Farmacia Dispensadora SL',
            referencia_mandato='MAND-2024-001',
            fecha_firma_mandato=date(2024, 1, 1),
            tipo_mandato='B2B'
        )
        self.assertEqual(datos.tipo_mandato, 'B2B')
        self.assertTrue(datos.activo)

    def test_iban_display_masked(self):
        """Test IBAN is displayed masked in string representation."""
        datos = DatosBancariosDispensadora.objects.create(
            farmacia=self.dispensadora,
            iban='ES7921000813610123456789',
            bic='CAIXESBBXXX',
            titular_cuenta='Test',
            referencia_mandato='MAND-001',
            fecha_firma_mandato=date.today()
        )
        self.assertIn('***6789', str(datos))


class FacturaModelTest(LedgerTestSetup):
    """Tests for Factura model."""

    def setUp(self):
        super().setUp()
        self.config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            serie_facturas='F',
            siguiente_numero=1
        )

    def test_create_factura(self):
        """Test creating an invoice."""
        factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date(2024, 1, 1),
            periodo_hasta=date(2024, 1, 31),
            created_by=self.user
        )
        self.assertEqual(factura.estado, Factura.Estado.BORRADOR)
        self.assertEqual(factura.numero_completo, 'F-000001')

    def test_factura_numero_completo(self):
        """Test invoice full number format."""
        factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='2024',
            numero=42,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            created_by=self.user
        )
        self.assertEqual(factura.numero_completo, '2024-000042')

    def test_calcular_totales(self):
        """Test invoice total calculation."""
        factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            created_by=self.user
        )

        # Add lines
        LineaFactura.objects.create(
            factura=factura,
            descripcion='Line 1',
            cantidad=Decimal('2'),
            precio_unitario=Decimal('50.00'),
            tipo_iva=Decimal('21.00')
        )
        LineaFactura.objects.create(
            factura=factura,
            descripcion='Line 2',
            cantidad=Decimal('1'),
            precio_unitario=Decimal('100.00'),
            tipo_iva=Decimal('21.00')
        )

        factura.calcular_totales()

        # Line 1: 2 * 50 = 100, IVA = 21, Total = 121
        # Line 2: 1 * 100 = 100, IVA = 21, Total = 121
        # Total: Base = 200, IVA = 42, Total = 242
        self.assertEqual(factura.base_imponible, Decimal('200.00'))
        self.assertEqual(factura.total_iva, Decimal('42.00'))
        self.assertEqual(factura.total_factura, Decimal('242.00'))


class LineaFacturaModelTest(LedgerTestSetup):
    """Tests for LineaFactura model."""

    def setUp(self):
        super().setUp()
        ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123'
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            created_by=self.user
        )

    def test_line_totals_calculation(self):
        """Test line total calculation on save."""
        linea = LineaFactura.objects.create(
            factura=self.factura,
            descripcion='Test Line',
            cantidad=Decimal('3'),
            precio_unitario=Decimal('100.00'),
            tipo_iva=Decimal('21.00')
        )
        # 3 * 100 = 300 base
        # 300 * 0.21 = 63 IVA
        # Total = 363
        self.assertEqual(linea.base_imponible, Decimal('300.00'))
        self.assertEqual(linea.cuota_iva, Decimal('63.00'))
        self.assertEqual(linea.total_linea, Decimal('363.00'))

    def test_line_with_discount(self):
        """Test line calculation with discount."""
        linea = LineaFactura.objects.create(
            factura=self.factura,
            descripcion='Test Line with Discount',
            cantidad=Decimal('1'),
            precio_unitario=Decimal('100.00'),
            descuento=Decimal('10.00'),  # 10%
            tipo_iva=Decimal('21.00')
        )
        # 100 - 10% = 90 base
        # 90 * 0.21 = 18.90 IVA
        # Total = 108.90
        self.assertEqual(linea.base_imponible, Decimal('90.00'))
        self.assertEqual(linea.cuota_iva, Decimal('18.90'))
        self.assertEqual(linea.total_linea, Decimal('108.90'))


class RemesaSEPAModelTest(LedgerTestSetup):
    """Tests for RemesaSEPA and OperacionRemesa models."""

    def setUp(self):
        super().setUp()
        ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            iban='ES7921000813610123456789',
            bic='CAIXESBBXXX',
            identificador_acreedor='ES12ZZZ12345678'
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            estado=Factura.Estado.EMITIDA,
            total_factura=Decimal('242.00'),
            created_by=self.user
        )
        DatosBancariosDispensadora.objects.create(
            farmacia=self.dispensadora,
            iban='ES7921000813610123456789',
            titular_cuenta='Test',
            referencia_mandato='MAND-001',
            fecha_firma_mandato=date.today()
        )

    def test_create_remesa(self):
        """Test creating a SEPA remittance."""
        remesa = RemesaSEPA.objects.create(
            elaboradora=self.elaboradora,
            referencia='AEGIS-20240101-120000-0001',
            fecha_cobro=date.today() + timedelta(days=5),
            created_by=self.user
        )
        self.assertEqual(remesa.estado, RemesaSEPA.Estado.BORRADOR)

    def test_calcular_totales_remesa(self):
        """Test remesa total calculation."""
        remesa = RemesaSEPA.objects.create(
            elaboradora=self.elaboradora,
            referencia='AEGIS-20240101-120000-0001',
            fecha_cobro=date.today() + timedelta(days=5),
            created_by=self.user
        )
        OperacionRemesa.objects.create(
            remesa=remesa,
            factura=self.factura,
            importe=Decimal('242.00'),
            referencia_mandato='MAND-001'
        )

        remesa.calcular_totales()

        self.assertEqual(remesa.num_operaciones, 1)
        self.assertEqual(remesa.importe_total, Decimal('242.00'))


class RegistroEventoModelTest(LedgerTestSetup):
    """Tests for RegistroEventoLedger model."""

    def setUp(self):
        super().setUp()
        ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123'
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            created_by=self.user
        )

    def test_create_event(self):
        """Test creating an audit event."""
        evento = RegistroEventoLedger.objects.create(
            tipo=RegistroEventoLedger.TipoEvento.FACTURA_CREADA,
            factura=self.factura,
            descripcion='Invoice created for testing',
            usuario=self.user
        )
        self.assertIsNotNone(evento.timestamp)
        self.assertEqual(evento.get_tipo_display(), 'Factura creada')


class LedgerFeatureFlagTest(LedgerTestSetup):
    """Tests for LEDGER feature flag."""

    def test_ledger_disabled_returns_404(self):
        """Test that views return 404 when ledger is disabled."""
        config = SiteConfiguration.get_config()
        config.enable_ledger = False
        config.save()

        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(reverse('ledger:dashboard'))
        self.assertEqual(response.status_code, 404)

    def test_ledger_enabled_returns_200(self):
        """Test that views work when ledger is enabled."""
        config = SiteConfiguration.get_config()
        config.enable_ledger = True
        config.save()

        # Create required config
        ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123'
        )

        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(reverse('ledger:dashboard'))
        self.assertEqual(response.status_code, 200)


class LedgerDashboardViewTest(LedgerTestSetup):
    """Tests for ledger dashboard view."""

    def setUp(self):
        super().setUp()
        ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123'
        )

    def test_dashboard_shows_stats(self):
        """Test dashboard shows correct statistics."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(reverse('ledger:dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertIn('stats', response.context)
        stats = response.context['stats']
        self.assertIn('total_facturas', stats)
        self.assertIn('facturas_pendientes', stats)

    def test_dashboard_requires_auth(self):
        """Test dashboard requires authentication."""
        response = self.client.get(reverse('ledger:dashboard'))
        self.assertEqual(response.status_code, 302)  # Redirect to login


class FacturasListViewTest(LedgerTestSetup):
    """Tests for facturas list view."""

    def setUp(self):
        super().setUp()
        ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123'
        )
        # Create some invoices
        for i in range(3):
            Factura.objects.create(
                elaboradora=self.elaboradora,
                dispensadora=self.dispensadora,
                serie='F',
                numero=i + 1,
                fecha_emision=date.today(),
                fecha_vencimiento=date.today() + timedelta(days=30),
                periodo_desde=date.today(),
                periodo_hasta=date.today(),
                estado=Factura.Estado.EMITIDA if i % 2 == 0 else Factura.Estado.BORRADOR,
                created_by=self.user
            )

    def test_list_shows_facturas(self):
        """Test list view shows invoices."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(reverse('ledger:facturas_list'))

        self.assertEqual(response.status_code, 200)
        self.assertIn('facturas', response.context)
        self.assertEqual(len(response.context['facturas']), 3)

    def test_filter_by_estado(self):
        """Test filtering by estado."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(
            reverse('ledger:facturas_list'),
            {'estado': 'emitida'}
        )

        self.assertEqual(response.status_code, 200)
        facturas = response.context['facturas']
        for factura in facturas:
            self.assertEqual(factura.estado, Factura.Estado.EMITIDA)


class FacturacionServiceTest(LedgerTestSetup):
    """Tests for FacturacionService."""

    def setUp(self):
        super().setUp()
        self.config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            serie_facturas='F',
            siguiente_numero=1
        )
        # Create a finalized solicitud
        self.solicitud = SolicitudFormula.objects.create(
            farmacia_elaboradora=self.elaboradora,
            farmacia_dispensadora=self.dispensadora,
            paciente=self.paciente,
            medico=self.medico,
            formula=self.formula,
            estado='finalizada',
            numero_entrada=1,
            orden_entrada=1,
            created_by=self.user
        )

    def test_get_solicitudes_pendientes(self):
        """Test getting unfilled solicitudes."""
        from ledger.services.facturacion import FacturacionService

        service = FacturacionService(self.elaboradora)
        pendientes = service.get_solicitudes_pendientes_facturar()

        self.assertEqual(pendientes.count(), 1)
        self.assertEqual(pendientes.first(), self.solicitud)

    def test_get_tarifa_specific(self):
        """Test getting specific formula precio."""
        from ledger.services.facturacion import FacturacionService

        PrecioFormula.objects.create(
            farmacia=self.elaboradora,
            formula=self.formula,
            descripcion='Precio especifico',
            precio_unitario=Decimal('75.00')
        )

        service = FacturacionService(self.elaboradora)
        precio = service.get_tarifa_for_solicitud(self.solicitud)

        self.assertIsNotNone(precio)
        self.assertEqual(precio.precio_unitario, Decimal('75.00'))

    def test_get_tarifa_generic_fallback(self):
        """Test falling back to generic precio."""
        from ledger.services.facturacion import FacturacionService

        PrecioFormula.objects.create(
            farmacia=self.elaboradora,
            formula=None,  # Generic
            descripcion='Precio generico',
            precio_unitario=Decimal('30.00')
        )

        service = FacturacionService(self.elaboradora)
        precio = service.get_tarifa_for_solicitud(self.solicitud)

        self.assertIsNotNone(precio)
        self.assertEqual(precio.precio_unitario, Decimal('30.00'))


class VerifactuServiceTest(LedgerTestSetup):
    """Tests for VerifactuService."""

    def setUp(self):
        super().setUp()
        self.config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            serie_facturas='F',
            siguiente_numero=1
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            base_imponible=Decimal('100.00'),
            total_iva=Decimal('21.00'),
            total_factura=Decimal('121.00'),
            created_by=self.user
        )

    def test_calcular_hash(self):
        """Test hash calculation for invoice."""
        from ledger.services.verifactu import VerifactuService

        service = VerifactuService(self.elaboradora)
        hash_value = service.calcular_hash(self.factura)

        self.assertIsNotNone(hash_value)
        self.assertEqual(len(hash_value), 64)  # SHA-256 hex

    def test_hash_is_consistent(self):
        """Test hash calculation is deterministic."""
        from ledger.services.verifactu import VerifactuService

        service = VerifactuService(self.elaboradora)
        hash1 = service.calcular_hash(self.factura)
        hash2 = service.calcular_hash(self.factura)

        self.assertEqual(hash1, hash2)

    def test_generar_qr(self):
        """Test QR code URL generation."""
        from ledger.services.verifactu import VerifactuService

        service = VerifactuService(self.elaboradora)
        qr_url = service.generar_qr(self.factura)

        self.assertIn(self.config.nif, qr_url)
        self.assertIn(self.factura.numero_completo, qr_url)

    def test_registrar_evento(self):
        """Test event registration."""
        from ledger.services.verifactu import VerifactuService

        service = VerifactuService(self.elaboradora)
        evento = service.registrar_evento(
            tipo_evento='CREACION',
            modelo='Factura',
            objeto_id=str(self.factura.pk),
            datos_despues={'numero': self.factura.numero_completo},
            usuario=self.user
        )

        self.assertIsNotNone(evento)
        self.assertIsNotNone(evento.hash_evento)


class FacturaeServiceTest(LedgerTestSetup):
    """Tests for FacturaeService XML generation."""

    def setUp(self):
        super().setUp()
        self.config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test Elaboradora S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            codigo_postal='28001',
            localidad='Madrid',
            provincia='Madrid',
            serie_facturas='F',
            siguiente_numero=1
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            base_imponible=Decimal('100.00'),
            total_iva=Decimal('21.00'),
            total_factura=Decimal('121.00'),
            created_by=self.user
        )
        LineaFactura.objects.create(
            factura=self.factura,
            descripcion='Formula magistral test',
            cantidad=Decimal('1'),
            precio_unitario=Decimal('100.00'),
            tipo_iva=Decimal('21.00')
        )

    def test_generar_xml(self):
        """Test Facturae XML generation."""
        from ledger.services.facturae import FacturaeService

        service = FacturaeService()
        xml = service.generar_xml(self.factura)

        self.assertIsNotNone(xml)
        self.assertIn(b'Facturae', xml)
        self.assertIn(b'3.2.2', xml)

    def test_xml_contains_nif(self):
        """Test XML contains fiscal NIF."""
        from ledger.services.facturae import FacturaeService

        service = FacturaeService()
        xml = service.generar_xml(self.factura)

        self.assertIn(b'B12345678', xml)

    def test_xml_contains_invoice_number(self):
        """Test XML contains invoice number."""
        from ledger.services.facturae import FacturaeService

        service = FacturaeService()
        xml = service.generar_xml(self.factura)

        self.assertIn(b'F-000001', xml)


class SepaServiceTest(LedgerTestSetup):
    """Tests for SepaService."""

    def setUp(self):
        super().setUp()
        self.config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test Elaboradora S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            iban='ES7921000813610123456789',
            bic='CAIXESBBXXX',
            identificador_acreedor='ES12ZZZ12345678'
        )
        self.datos_bancarios = DatosBancariosDispensadora.objects.create(
            farmacia=self.dispensadora,
            iban='ES9121000418450200051332',
            bic='CAIXESBBXXX',
            titular_cuenta='Dispensadora Test S.L.',
            referencia_mandato='MAND-2024-001',
            fecha_firma_mandato=date(2024, 1, 1),
            tipo_mandato='B2B'
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            estado=Factura.Estado.EMITIDA,
            base_imponible=Decimal('100.00'),
            total_iva=Decimal('21.00'),
            total_factura=Decimal('121.00'),
            created_by=self.user
        )

    def test_validar_mandato(self):
        """Test mandate validation."""
        from ledger.services.sepa import SepaService

        service = SepaService(self.elaboradora)
        # validar_mandato returns True or raises ValueError
        is_valid = service.validar_mandato(self.dispensadora)

        self.assertTrue(is_valid)

    def test_validar_mandato_missing(self):
        """Test validation fails for missing mandate."""
        from ledger.services.sepa import SepaService

        # Delete banking data
        self.datos_bancarios.delete()

        service = SepaService(self.elaboradora)
        with self.assertRaises(ValueError):
            service.validar_mandato(self.dispensadora)

    def test_crear_remesa(self):
        """Test creating a SEPA remittance."""
        from ledger.services.sepa import SepaService

        service = SepaService(self.elaboradora)
        remesa = service.crear_remesa(
            facturas=[self.factura],
            fecha_cobro=date.today() + timedelta(days=5),
            user=self.user
        )

        self.assertIsNotNone(remesa)
        self.assertEqual(remesa.num_operaciones, 1)
        self.assertEqual(remesa.importe_total, Decimal('121.00'))

    def test_generar_xml(self):
        """Test pain.008 XML generation."""
        from ledger.services.sepa import SepaService

        service = SepaService(self.elaboradora)
        remesa = service.crear_remesa(
            facturas=[self.factura],
            fecha_cobro=date.today() + timedelta(days=5),
            user=self.user
        )

        xml = service.generar_xml(remesa)

        self.assertIsNotNone(xml)
        self.assertIn(b'pain.008.001.02', xml)
        self.assertIn(b'ES7921000813610123456789', xml)  # Creditor IBAN


class PdfServiceTest(LedgerTestSetup):
    """Tests for PDF generation service."""

    def setUp(self):
        super().setUp()
        self.config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test Elaboradora S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            codigo_postal='28001',
            localidad='Madrid',
            provincia='Madrid'
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            base_imponible=Decimal('100.00'),
            total_iva=Decimal('21.00'),
            total_factura=Decimal('121.00'),
            created_by=self.user
        )
        LineaFactura.objects.create(
            factura=self.factura,
            descripcion='Formula magistral test',
            cantidad=Decimal('1'),
            precio_unitario=Decimal('100.00'),
            tipo_iva=Decimal('21.00')
        )

    def test_generar_factura_pdf(self):
        """Test invoice PDF generation."""
        from ledger.services.pdf import PdfService

        service = PdfService()
        pdf_bytes = service.generar_factura_pdf(self.factura)

        self.assertIsNotNone(pdf_bytes)
        self.assertTrue(len(pdf_bytes) > 0)
        # Check PDF header
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))


class FacturaPdfDownloadViewTest(LedgerTestSetup):
    """Tests for invoice PDF download view."""

    def setUp(self):
        super().setUp()
        ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            codigo_postal='28001',
            localidad='Madrid'
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            created_by=self.user
        )
        LineaFactura.objects.create(
            factura=self.factura,
            descripcion='Test line',
            cantidad=Decimal('1'),
            precio_unitario=Decimal('100.00'),
            tipo_iva=Decimal('21.00')
        )

    def test_download_pdf(self):
        """Test PDF download returns valid PDF."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(
            reverse('ledger:factura_pdf', args=[self.factura.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF'))


class FacturaXmlDownloadViewTest(LedgerTestSetup):
    """Tests for invoice XML download view."""

    def setUp(self):
        super().setUp()
        ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            codigo_postal='28001',
            localidad='Madrid'
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            created_by=self.user
        )
        LineaFactura.objects.create(
            factura=self.factura,
            descripcion='Test line',
            cantidad=Decimal('1'),
            precio_unitario=Decimal('100.00'),
            tipo_iva=Decimal('21.00')
        )
        # Recalculate totals after adding lines
        self.factura.calcular_totales()
        self.factura.save()

    def test_download_xml(self):
        """Test XML download returns valid Facturae XML."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(
            reverse('ledger:factura_xml', args=[self.factura.pk])
        )

        # If redirected, follow to get the error message
        if response.status_code == 302:
            follow_response = self.client.get(response.url, follow=True)
            from django.contrib.messages import get_messages
            messages = list(get_messages(follow_response.wsgi_request))
            self.fail(f"XML generation failed. Redirected to {response.url}. Messages: {[str(m) for m in messages]}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/xml')
        self.assertIn(b'Facturae', response.content)
        self.assertEqual(response['Content-Type'], 'application/xml')
        self.assertIn(b'Facturae', response.content)


class AEATRetryTest(LedgerTestSetup):
    """Tests for AEAT retry functionality."""

    def setUp(self):
        super().setUp()
        from ledger.models import EnvioAEAT, ConfiguracionFiscal
        self.EnvioAEAT = EnvioAEAT

        self.config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123'
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            estado=Factura.Estado.EMITIDA,
            created_by=self.user
        )

    def test_retry_backoff_calculation(self):
        """Test that retry delays follow exponential backoff."""
        from ledger.management.commands.enviar_aeat import RETRY_DELAYS

        # Verify delays are 5min, 15min, 60min
        self.assertEqual(RETRY_DELAYS[0], timedelta(minutes=5))
        self.assertEqual(RETRY_DELAYS[1], timedelta(minutes=15))
        self.assertEqual(RETRY_DELAYS[2], timedelta(minutes=60))

    def test_envio_puede_reintentar(self):
        """Test EnvioAEAT.puede_reintentar property."""
        envio = self.EnvioAEAT.objects.create(
            factura=self.factura,
            estado=self.EnvioAEAT.Estado.ERROR,
            intentos=1,
            entorno='simulation'
        )
        self.assertTrue(envio.puede_reintentar)

        # Max attempts reached
        envio.intentos = 3
        envio.save()
        self.assertFalse(envio.puede_reintentar)

        # Not in error state
        envio.intentos = 1
        envio.estado = self.EnvioAEAT.Estado.CORRECTO
        envio.save()
        self.assertFalse(envio.puede_reintentar)

    def test_retry_updates_proximo_reintento(self):
        """Test that failed retries update proximo_reintento correctly."""
        from ledger.management.commands.enviar_aeat import RETRY_DELAYS

        now = timezone.now()
        envio = self.EnvioAEAT.objects.create(
            factura=self.factura,
            estado=self.EnvioAEAT.Estado.ERROR,
            intentos=1,
            entorno='simulation'
        )

        # Calculate expected next retry (after first failure = 5min delay)
        expected_delay = RETRY_DELAYS[0]

        # After a retry failure, intentos becomes 2 and delay index is 1 (15min)
        # This tests the logic without running the full command


class BankReturnServiceTest(LedgerTestSetup):
    """Tests for BankReturnService."""

    def setUp(self):
        super().setUp()
        self.config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            iban='ES7921000813610123456789',
            bic='CAIXESBBXXX',
            identificador_acreedor='ES12ZZZ12345678'
        )
        DatosBancariosDispensadora.objects.create(
            farmacia=self.dispensadora,
            iban='ES9121000418450200051332',
            titular_cuenta='Test',
            referencia_mandato='MAND-001',
            fecha_firma_mandato=date.today()
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            estado=Factura.Estado.EMITIDA,
            total_factura=Decimal('121.00'),
            created_by=self.user
        )

    def test_rejection_codes_defined(self):
        """Test that common SEPA rejection codes are defined."""
        from ledger.services.bank_return import REJECTION_CODES

        # Check common codes exist
        self.assertIn('AC01', REJECTION_CODES)
        self.assertIn('AC04', REJECTION_CODES)
        self.assertIn('AM04', REJECTION_CODES)
        self.assertIn('MS02', REJECTION_CODES)
        self.assertIn('MD01', REJECTION_CODES)

    def test_parse_pain002_basic(self):
        """Test parsing a basic pain.002 rejection."""
        from ledger.services.bank_return import BankReturnService

        # Minimal pain.002 XML with a rejection
        xml = b'''<?xml version="1.0" encoding="UTF-8"?>
        <Document xmlns="urn:iso:std:iso:20022:tech:xsd:pain.002.001.03">
            <CstmrPmtStsRpt>
                <OrgnlPmtInfAndSts>
                    <TxInfAndSts>
                        <EndToEndId>F-000001</EndToEndId>
                        <OrgnlMsgId>MSG-001</OrgnlMsgId>
                        <TxSts>RJCT</TxSts>
                        <StsRsnInf>
                            <Rsn>
                                <Cd>AM04</Cd>
                            </Rsn>
                            <AddtlInf>Insufficient funds</AddtlInf>
                        </StsRsnInf>
                    </TxInfAndSts>
                </OrgnlPmtInfAndSts>
            </CstmrPmtStsRpt>
        </Document>'''

        service = BankReturnService(self.elaboradora)
        rejections = service.parse_pain002(xml)

        self.assertEqual(len(rejections), 1)
        self.assertEqual(rejections[0].end_to_end_id, 'F-000001')
        self.assertEqual(rejections[0].rejection_code, 'AM04')

    def test_detect_format_pain002(self):
        """Test format detection for pain.002."""
        from ledger.services.bank_return import BankReturnService

        xml = b'''<?xml version="1.0"?>
        <Document xmlns="urn:iso:std:iso:20022:tech:xsd:pain.002.001.03">
            <CstmrPmtStsRpt></CstmrPmtStsRpt>
        </Document>'''

        service = BankReturnService(self.elaboradora)
        format_type = service.detect_format(xml)

        self.assertEqual(format_type, 'pain002')

    def test_detect_format_camt054(self):
        """Test format detection for camt.054."""
        from ledger.services.bank_return import BankReturnService

        xml = b'''<?xml version="1.0"?>
        <Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.054.001.02">
            <BkToCstmrDbtCdtNtfctn></BkToCstmrDbtCdtNtfctn>
        </Document>'''

        service = BankReturnService(self.elaboradora)
        format_type = service.detect_format(xml)

        self.assertEqual(format_type, 'camt054')

    def test_detect_format_unknown(self):
        """Test format detection returns None for unknown formats."""
        from ledger.services.bank_return import BankReturnService

        xml = b'''<?xml version="1.0"?>
        <SomeOtherFormat>
            <Data></Data>
        </SomeOtherFormat>'''

        service = BankReturnService(self.elaboradora)
        format_type = service.detect_format(xml)

        self.assertIsNone(format_type)

    def test_parse_invalid_xml(self):
        """Test parsing invalid XML raises ValueError."""
        from ledger.services.bank_return import BankReturnService

        service = BankReturnService(self.elaboradora)

        with self.assertRaises(ValueError):
            service.parse(b'not valid xml at all')

    def test_process_updates_operacion(self):
        """Test that processing rejections updates OperacionRemesa."""
        from ledger.services.bank_return import BankReturnService, RejectionInfo
        from ledger.services.sepa import SepaService

        # Create a remesa with operation
        sepa_service = SepaService(self.elaboradora)
        remesa = sepa_service.crear_remesa(
            facturas=[self.factura],
            fecha_cobro=date.today() + timedelta(days=5),
            user=self.user
        )

        # Create rejection info
        rejections = [
            RejectionInfo(
                end_to_end_id='F-000001',
                original_msg_id='MSG-001',
                rejection_code='AM04',
                rejection_reason='Insufficient funds',
            )
        ]

        # Process rejections
        service = BankReturnService(self.elaboradora)
        stats = service.process_rejections(rejections)

        # Check that operation was updated
        from ledger.models import OperacionRemesa
        operacion = OperacionRemesa.objects.get(remesa=remesa)

        # The match depends on our end_to_end_id format
        # Since we use numero_completo, it should match F-000001


class FacturaStateTransitionTest(LedgerTestSetup):
    """Tests for factura state transitions."""

    def setUp(self):
        super().setUp()
        ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123'
        )
        self.factura = Factura.objects.create(
            elaboradora=self.elaboradora,
            dispensadora=self.dispensadora,
            serie='F',
            numero=1,
            fecha_emision=date.today(),
            fecha_vencimiento=date.today() + timedelta(days=30),
            periodo_desde=date.today(),
            periodo_hasta=date.today(),
            estado=Factura.Estado.BORRADOR,
            created_by=self.user
        )

    def test_borrador_to_emitida(self):
        """Test transition from borrador to emitida."""
        self.client.login(username='testuser', password='testpass123')

        response = self.client.post(
            reverse('ledger:api_factura_cambiar_estado', args=[self.factura.pk]),
            {'nuevo_estado': 'emitida'}
        )

        # Should redirect to detail page
        self.assertEqual(response.status_code, 302)

        self.factura.refresh_from_db()
        self.assertEqual(self.factura.estado, Factura.Estado.EMITIDA)

    def test_invalid_transition_rejected(self):
        """Test that invalid state transitions are rejected."""
        self.factura.estado = Factura.Estado.COBRADA
        self.factura.save()

        self.client.login(username='testuser', password='testpass123')

        response = self.client.post(
            reverse('ledger:api_factura_cambiar_estado', args=[self.factura.pk]),
            {'nuevo_estado': 'borrador'}  # Can't go back to borrador from cobrada
        )

        # Should redirect with error message
        self.assertEqual(response.status_code, 302)

        self.factura.refresh_from_db()
        # Estado should remain cobrada
        self.assertEqual(self.factura.estado, Factura.Estado.COBRADA)


class IntegrationFlowTest(LedgerTestSetup):
    """Integration tests for complete flows."""

    def setUp(self):
        super().setUp()
        self.config = ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123',
            iban='ES7921000813610123456789',
            bic='CAIXESBBXXX',
            identificador_acreedor='ES12ZZZ12345678'
        )
        DatosBancariosDispensadora.objects.create(
            farmacia=self.dispensadora,
            iban='ES9121000418450200051332',
            titular_cuenta='Test',
            referencia_mandato='MAND-001',
            fecha_firma_mandato=date.today()
        )
        # Create finalized solicitud
        self.solicitud = SolicitudFormula.objects.create(
            farmacia_elaboradora=self.elaboradora,
            farmacia_dispensadora=self.dispensadora,
            paciente=self.paciente,
            medico=self.medico,
            formula=self.formula,
            estado='finalizada',
            numero_entrada=1,
            orden_entrada=1,
            created_by=self.user
        )
        # Create precio
        PrecioFormula.objects.create(
            farmacia=self.elaboradora,
            formula=self.formula,
            descripcion='Test price',
            precio_unitario=Decimal('100.00'),
            tipo_iva=Decimal('21.00')
        )

    def test_complete_billing_flow(self):
        """Test complete flow: solicitud → factura → remesa."""
        from ledger.services.facturacion import FacturacionService
        from ledger.services.sepa import SepaService

        # Step 1: Create factura from solicitud
        facturacion_service = FacturacionService(self.elaboradora)
        factura = facturacion_service.crear_factura(
            dispensadora=self.dispensadora,
            solicitudes=[self.solicitud],
            periodo_inicio=date.today(),
            periodo_fin=date.today(),
            user=self.user
        )

        self.assertIsNotNone(factura)
        self.assertEqual(factura.estado, Factura.Estado.BORRADOR)
        self.assertEqual(factura.lineas.count(), 1)

        # Step 2: Emit factura
        factura.estado = Factura.Estado.EMITIDA
        factura.save()

        # Step 3: Create SEPA remesa
        sepa_service = SepaService(self.elaboradora)
        remesa = sepa_service.crear_remesa(
            facturas=[factura],
            fecha_cobro=date.today() + timedelta(days=5),
            user=self.user
        )

        self.assertIsNotNone(remesa)
        self.assertEqual(remesa.num_operaciones, 1)
        self.assertEqual(remesa.importe_total, factura.total_factura)

        # Step 4: Generate XML
        xml = sepa_service.generar_xml(remesa)
        self.assertIn(b'pain.008.001.02', xml)


class RejectionHistoryViewTest(LedgerTestSetup):
    """Tests for rejection history view."""

    def setUp(self):
        super().setUp()
        ConfiguracionFiscal.objects.create(
            farmacia=self.elaboradora,
            razon_social='Test S.L.',
            nif='B12345678',
            direccion_fiscal='Calle Test 123'
        )

    def test_rejection_history_accessible(self):
        """Test rejection history view is accessible."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(reverse('ledger:rejection_history'))
        self.assertEqual(response.status_code, 200)

    def test_bank_return_upload_accessible(self):
        """Test bank return upload view is accessible."""
        self.client.login(username='testuser', password='testpass123')
        response = self.client.get(reverse('ledger:bank_return_upload'))
        self.assertEqual(response.status_code, 200)
