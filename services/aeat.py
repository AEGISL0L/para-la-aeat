"""
AEAT VERI*FACTU SOAP service.

Handles communication with AEAT's VERI*FACTU web service for:
- Invoice submission (RegistroAlta)
- Invoice cancellation (RegistroBaja)
- Query of submitted records

Supports two authentication methods:
1. Certificate file (.p12/.pfx) - Traditional PKCS#12 certificate
2. PKCS#11 smart card (DNIe) - Direct card reader access

Requires:
- zeep (SOAP client)
- Valid digital certificate (.p12/.pfx) OR
- python-pkcs11 (for smart card support)

References:
- https://sede.agenciatributaria.gob.es/Sede/iva/sistemas-informaticos-facturacion-verifactu.html
- https://www.agenciatributaria.es/AEAT.desarrolladores/
"""
import base64
import hashlib
import logging
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional, List, Dict, Any, Tuple, Callable
from pathlib import Path

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)


# PKCS#11 PIN callback storage (for interactive PIN entry)
_pkcs11_pin_callback: Optional[Callable[[], str]] = None


def set_pkcs11_pin_callback(callback: Callable[[], str]):
    """
    Set a callback function to request the PKCS#11 PIN from the user.

    The callback should return the PIN as a string, or raise an exception
    to cancel the operation.

    Example:
        def ask_pin():
            return input("Enter DNIe PIN: ")
        set_pkcs11_pin_callback(ask_pin)
    """
    global _pkcs11_pin_callback
    _pkcs11_pin_callback = callback


def get_pkcs11_pin() -> str:
    """
    Get the PKCS#11 PIN using the configured callback.

    Raises:
        ValueError: If no PIN callback is configured
    """
    if _pkcs11_pin_callback is None:
        raise ValueError(
            "No PKCS#11 PIN callback configured. "
            "Call set_pkcs11_pin_callback() first."
        )
    return _pkcs11_pin_callback()


@dataclass
class AEATResponse:
    """Response from AEAT VERI*FACTU service."""
    success: bool
    csv: Optional[str] = None  # Código Seguro de Verificación
    estado: Optional[str] = None  # Correcto, ParcialmenteCorrecto, Incorrecto
    errores: Optional[List[Dict[str, str]]] = None
    raw_response: Optional[Any] = None


class AEATService:
    """
    AEAT VERI*FACTU SOAP web service client.

    Handles the transmission of billing records to Spain's tax authority
    through the VERI*FACTU system using SOAP 1.1 protocol.

    Usage:
        service = AEATService(configuracion_fiscal)
        response = service.enviar_factura(factura)
        if response.success:
            print(f"CSV: {response.csv}")

    Environments:
        - testing: prewww1.aeat.es (requires certificate)
        - production: www1.agenciatributaria.gob.es (requires certificate)
        - simulation: No real connection - validates data and returns simulated responses
                      Use for development/testing without a certificate
    """

    # SOAP Endpoints
    ENDPOINTS = {
        'testing': 'https://prewww1.aeat.es/wlpl/TIKE-CONT/ws/SistemaFacturacion/VerifactuSOAP',
        'production': 'https://www1.agenciatributaria.gob.es/wlpl/TIKE-CONT/ws/SistemaFacturacion/VerifactuSOAP',
        'simulation': None,  # No real endpoint - simulated responses
    }

    # WSDL locations
    WSDL = {
        'testing': 'https://prewww2.aeat.es/static_files/common/internet/dep/aplicaciones/es/aeat/tikeV1.0/cont/ws/SistemaFacturacion.wsdl',
        'production': 'https://www2.agenciatributaria.gob.es/static_files/common/internet/dep/aplicaciones/es/aeat/tike/cont/ws/SistemaFacturacion.wsdl',
        'simulation': None,  # No WSDL needed for simulation
    }

    # XML Namespaces
    NAMESPACE = {
        'testing': 'https://prewww2.aeat.es/static_files/common/internet/dep/aplicaciones/es/aeat/tikeV1.0/cont/ws/',
        'production': 'https://www2.agenciatributaria.gob.es/static_files/common/internet/dep/aplicaciones/es/aeat/tike/cont/ws/',
        'simulation': 'urn:simulation:verifactu',
    }

    # Invoice types (L2)
    TIPO_FACTURA = {
        'completa': 'F1',
        'simplificada': 'F2',
        'sustitucion_simplificadas': 'F3',  # FAQ 27: Facturas en sustitución de simplificadas
        'rectificativa_80_1_2_6': 'R1',
        'rectificativa_80_3': 'R2',
        'rectificativa_80_4': 'R3',
        'rectificativa_resto': 'R4',
        'rectificativa_simplificada': 'R5',
    }

    # L1 - Tipo de impuesto (FAQ 23, 24, 26)
    IMPUESTO = {
        'iva': '01',
        'ipsi': '02',  # Ceuta y Melilla - NO requiere ClaveRegimen (FAQ 26)
        'igic': '03',  # Canarias
    }

    # L8A - Tax regime keys for IVA
    CLAVE_REGIMEN = {
        'general': '01',
        'exportacion': '02',
        'exento': '03',
        'bienes_usados': '04',
        'oro_inversion': '05',
        'grupos_entidades': '06',
        'criterio_caja': '07',
        'ipsi_igic': '08',
        'agencias_viajes': '09',
        'terceros': '10',
        'cobros_terceros': '11',
        'arrendamiento': '12',
        'factura_itpajd': '13',
        'factura_con_iva_pendiente': '14',
        'iva_importacion': '15',
    }

    # L8B - Claves de régimen IGIC (Canarias)
    CLAVE_REGIMEN_IGIC = {
        'general': '01',
        'exportacion': '02',
        'exento_art_25': '03',
        'exento_art_24': '04',
        'exento_art_10_27_otros': '05',
        'regimen_especial_comerciante_minorista': '06',
        'regimen_especial_agricultura_ganaderia': '07',
        'regimen_especial_bienes_usados': '08',
        'regimen_especial_agencias_viajes': '09',
        'recargo_equivalencia': '10',
        'regimen_especial_grupo_entidades': '11',
        'regimen_especial_criterio_caja': '12',
    }

    # L10 - Causas de exención (FAQ 21)
    CAUSA_EXENCION = {
        'E1': 'Exenta por artículo 20',
        'E2': 'Exenta por artículo 21',
        'E3': 'Exenta por artículo 22',
        'E4': 'Exenta por artículo 23 y 24',
        'E5': 'Exenta por artículo 25',
        'E6': 'Exenta por otros',
    }

    # L13 - Causas de no sujeción (FAQ 21 - equivalencias TicketBAI)
    CAUSA_NO_SUJECION = {
        'N1': 'No sujeta por artículo 7, 14, otros',  # OT en TicketBAI
        'N2': 'No sujeta por reglas de localización',  # RL, IE en TicketBAI
    }

    def __init__(self, configuracion_fiscal, environment: str = None):
        """
        Initialize AEAT service with fiscal configuration.

        Args:
            configuracion_fiscal: ConfiguracionFiscal model instance
            environment: 'testing' or 'production' (default: based on DEBUG)
        """
        self.config = configuracion_fiscal
        self.environment = environment or ('testing' if settings.DEBUG else 'production')
        self._client = None
        self._session = None
        self._temp_files = []
        self._pkcs11_session = None
        self._pkcs11_key = None
        self._pkcs11_lib = None
        self._pkcs11_cert_path = None

    @property
    def endpoint(self) -> str:
        """Get SOAP endpoint URL for current environment."""
        return self.ENDPOINTS[self.environment]

    @property
    def wsdl(self) -> str:
        """Get WSDL URL for current environment."""
        return self.WSDL[self.environment]

    @property
    def namespace(self) -> str:
        """Get XML namespace for current environment."""
        return self.NAMESPACE[self.environment]

    def _get_client(self):
        """
        Get or create SOAP client with certificate authentication.

        Supports two authentication methods:
        1. PKCS#12 file (.p12/.pfx)
        2. PKCS#11 smart card (DNIe)

        Returns:
            zeep.Client configured with certificate
        """
        if self._client is not None:
            return self._client

        try:
            from zeep import Client
            from zeep.transports import Transport
            from requests import Session
        except ImportError:
            raise ImportError("zeep library required. Install with: pip install zeep")

        # Determine authentication method
        tipo_cert = getattr(self.config, 'tipo_certificado', 'archivo')

        if tipo_cert == 'pkcs11':
            # PKCS#11 (smart card / DNIe)
            session = self._create_pkcs11_session()
        else:
            # Certificate file (.p12/.pfx)
            session = self._create_p12_session()

        # Create transport with session
        transport = Transport(session=session, timeout=30)

        # Create SOAP client
        self._client = Client(self.wsdl, transport=transport)
        self._session = session

        logger.info(
            "AEAT SOAP client initialized for %s (environment: %s, auth: %s)",
            self.config.farmacia.nombre,
            self.environment,
            tipo_cert
        )

        return self._client

    def _create_p12_session(self):
        """
        Create a requests Session with PKCS#12 certificate authentication.

        Returns:
            requests.Session configured with certificate
        """
        from requests import Session
        from cryptography.hazmat.primitives.serialization import pkcs12, Encoding, PrivateFormat, NoEncryption
        from cryptography import x509

        # Validate certificate is configured
        if not self.config.certificado_digital:
            raise ValueError(
                f"No hay certificado digital configurado para {self.config.farmacia.nombre}"
            )

        cert_path = self.config.certificado_digital.path
        if not Path(cert_path).exists():
            raise ValueError(f"Archivo de certificado no encontrado: {cert_path}")

        password = self.config.password_certificado
        if not password:
            raise ValueError("Contraseña del certificado no configurada")

        # Read and parse PKCS#12 file
        with open(cert_path, 'rb') as f:
            p12_data = f.read()

        try:
            private_key, certificate, additional_certs = pkcs12.load_key_and_certificates(
                p12_data,
                password.encode('utf-8')
            )
        except Exception as e:
            raise ValueError(f"Error al cargar certificado: {e}")

        # Create temp files for the certificate and key
        self._temp_files = []

        # Write certificate to temp file
        cert_pem = certificate.public_bytes(Encoding.PEM)
        cert_file = tempfile.NamedTemporaryFile(delete=False, suffix='.pem')
        cert_file.write(cert_pem)
        cert_file.close()
        self._temp_files.append(cert_file.name)

        # Write private key to temp file
        key_pem = private_key.private_bytes(
            Encoding.PEM,
            PrivateFormat.TraditionalOpenSSL,
            NoEncryption()
        )
        key_file = tempfile.NamedTemporaryFile(delete=False, suffix='.pem')
        key_file.write(key_pem)
        key_file.close()
        self._temp_files.append(key_file.name)

        # Create session with certificate
        session = Session()
        session.cert = (cert_file.name, key_file.name)

        logger.info("P12 certificate loaded successfully")
        return session

    def _create_pkcs11_session(self):
        """
        Create a requests Session with PKCS#11 (smart card) authentication.

        This uses the python-pkcs11 library to access the smart card
        and sign requests.

        Returns:
            requests.Session configured with PKCS#11
        """
        from requests import Session

        # Validate PKCS#11 is configured
        module_path = self.config.pkcs11_module
        if not module_path or not Path(module_path).exists():
            raise ValueError(
                f"Módulo PKCS#11 no encontrado: {module_path}. "
                f"Instala opensc y verifica la ruta."
            )

        try:
            import pkcs11
            from pkcs11 import Mechanism
            from pkcs11.util.rsa import sign
        except ImportError:
            raise ImportError(
                "python-pkcs11 library required for smart card support. "
                "Install with: pip install python-pkcs11"
            )

        # Load the PKCS#11 library
        try:
            lib = pkcs11.lib(module_path)
        except Exception as e:
            raise ValueError(f"Error cargando módulo PKCS#11: {e}")

        # Get the token (smart card)
        slots = lib.get_slots(token_present=True)
        if not slots:
            raise ValueError(
                "No se detecta tarjeta inteligente. "
                "Verifica que el DNIe está insertado correctamente."
            )

        slot = slots[self.config.pkcs11_slot] if self.config.pkcs11_slot < len(slots) else slots[0]
        token = slot.get_token()

        logger.info(
            "PKCS#11 token found: %s (manufacturer: %s)",
            token.label,
            token.manufacturer_id
        )

        # Get PIN (will call the callback)
        pin = get_pkcs11_pin()

        # Open session with PIN
        try:
            self._pkcs11_session = token.open(user_pin=pin)
        except Exception as e:
            raise ValueError(f"Error al abrir sesión PKCS#11 (PIN incorrecto?): {e}")

        # Find the signing key
        key_label = self.config.pkcs11_key_label
        if key_label:
            # Find specific key by label
            for key in self._pkcs11_session.get_objects({pkcs11.Attribute.CLASS: pkcs11.ObjectClass.PRIVATE_KEY}):
                if key[pkcs11.Attribute.LABEL] == key_label:
                    self._pkcs11_key = key
                    break
            else:
                raise ValueError(f"Clave privada '{key_label}' no encontrada en la tarjeta")
        else:
            # Use first signing key
            keys = list(self._pkcs11_session.get_objects({
                pkcs11.Attribute.CLASS: pkcs11.ObjectClass.PRIVATE_KEY,
                pkcs11.Attribute.SIGN: True
            }))
            if not keys:
                raise ValueError("No se encontró clave de firma en la tarjeta")
            self._pkcs11_key = keys[0]

        # Find the certificate
        certs = list(self._pkcs11_session.get_objects({
            pkcs11.Attribute.CLASS: pkcs11.ObjectClass.CERTIFICATE
        }))
        if not certs:
            raise ValueError("No se encontró certificado en la tarjeta")

        # Export certificate to temp file for the session
        cert_der = certs[0][pkcs11.Attribute.VALUE]
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import Encoding

        cert = x509.load_der_x509_certificate(bytes(cert_der))
        cert_pem = cert.public_bytes(Encoding.PEM)

        cert_file = tempfile.NamedTemporaryFile(delete=False, suffix='.pem')
        cert_file.write(cert_pem)
        cert_file.close()
        self._temp_files = [cert_file.name]

        # Create a custom session that uses the PKCS#11 key for signing
        # Note: This is a simplified implementation. For full TLS client auth,
        # we need a custom SSL context with the PKCS#11 key.
        session = Session()

        # Store reference to PKCS#11 objects for signing
        self._pkcs11_lib = lib
        self._pkcs11_cert_path = cert_file.name

        logger.info(
            "PKCS#11 session opened successfully (key: %s)",
            self._pkcs11_key[pkcs11.Attribute.LABEL] if pkcs11.Attribute.LABEL in self._pkcs11_key else 'unknown'
        )

        # For PKCS#11, we need to use a custom adapter or SSL context
        # This is complex because requests/urllib3 don't natively support PKCS#11
        # We'll use a workaround by creating a custom SSL context
        session = self._create_pkcs11_ssl_session()

        return session

    def _create_pkcs11_ssl_session(self):
        """
        Create a requests Session with custom SSL context for PKCS#11.

        This creates an SSL context that uses the PKCS#11 engine for
        private key operations.
        """
        from requests import Session
        from requests.adapters import HTTPAdapter
        import ssl
        import urllib3

        # Create custom SSL context
        # Note: OpenSSL ENGINE support for PKCS#11 requires libp11
        # This is a simplified approach - for production, consider using
        # a library like 'requests-pkcs11' or a custom transport

        class PKCS11Adapter(HTTPAdapter):
            """Custom adapter that uses PKCS#11 for SSL client auth."""

            def __init__(self, cert_path, pkcs11_session, pkcs11_key, **kwargs):
                self.cert_path = cert_path
                self.pkcs11_session = pkcs11_session
                self.pkcs11_key = pkcs11_key
                super().__init__(**kwargs)

            def init_poolmanager(self, *args, **kwargs):
                # Create SSL context with client certificate
                ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
                ctx.load_cert_chain(certfile=self.cert_path)
                # Note: The private key operations will need to be handled
                # by PKCS#11 - this requires ENGINE support in OpenSSL
                kwargs['ssl_context'] = ctx
                return super().init_poolmanager(*args, **kwargs)

        session = Session()

        # Mount the custom adapter for AEAT URLs
        adapter = PKCS11Adapter(
            cert_path=self._pkcs11_cert_path,
            pkcs11_session=self._pkcs11_session,
            pkcs11_key=self._pkcs11_key
        )
        session.mount('https://prewww1.aeat.es', adapter)
        session.mount('https://prewww2.aeat.es', adapter)
        session.mount('https://www1.agenciatributaria.gob.es', adapter)
        session.mount('https://www2.agenciatributaria.gob.es', adapter)

        return session

    def _get_certificate_path(self) -> Optional[str]:
        """
        Get path to certificate file (legacy method for compatibility).

        Returns:
            Path to certificate file or None
        """
        if not self.config.certificado_digital:
            return None

        cert_path = self.config.certificado_digital.path
        if Path(cert_path).exists():
            return cert_path

        return None

    def cleanup(self):
        """
        Clean up temporary files and PKCS#11 session.

        Call this when done with the service to release resources.
        """
        # Clean up temp files
        if hasattr(self, '_temp_files'):
            for f in self._temp_files:
                try:
                    os.unlink(f)
                except OSError:
                    pass
            self._temp_files = []

        # Close PKCS#11 session
        if hasattr(self, '_pkcs11_session') and self._pkcs11_session:
            try:
                self._pkcs11_session.close()
            except Exception as e:
                logger.debug("Failed to close PKCS#11 session: %s", e)
            self._pkcs11_session = None

    def __del__(self):
        """Cleanup on garbage collection."""
        self.cleanup()

    def _build_cabecera(self) -> dict:
        """
        Build request header (Cabecera) element.

        Returns:
            Dictionary with header data
        """
        return {
            'ObligadoEmision': {
                'NombreRazon': self.config.razon_social,
                'NIF': self.config.nif,
            }
        }

    def _build_id_factura(self, factura) -> dict:
        """
        Build invoice identification (IDFactura) element.

        Args:
            factura: Factura model instance

        Returns:
            Dictionary with invoice ID data
        """
        return {
            'IDEmisorFactura': self.config.nif,
            'NumSerieFactura': factura.numero_completo,
            'FechaExpedicionFactura': factura.fecha_emision.strftime('%Y-%m-%d'),
        }

    def _build_desglose(self, factura) -> dict:
        """
        Build tax breakdown (Desglose) element.

        Según FAQ 23, 24, 26:
        - Campo 'Impuesto' es obligatorio: '01'=IVA, '02'=IPSI, '03'=IGIC
        - IPSI (02) NO requiere ClaveRegimen
        - IVA (01) y IGIC (03) SÍ requieren ClaveRegimen

        Args:
            factura: Factura model instance

        Returns:
            Dictionary with tax breakdown data
        """
        # Determine tax type (default: IVA)
        tipo_impuesto = getattr(self.config, 'tipo_impuesto', 'iva')
        codigo_impuesto = self.IMPUESTO.get(tipo_impuesto, '01')

        # Determine tax regime (only for IVA and IGIC, not IPSI)
        clave_regimen = '01'  # General regime by default
        if self.config.exento_iva:
            clave_regimen = '03'  # Exento

        # Build breakdown
        detalles = []

        if self.config.exento_iva:
            detalle = {
                'Impuesto': codigo_impuesto,  # FAQ 23: Campo obligatorio
                'CalificacionOperacion': 'E1',  # Exenta
                'BaseImponible': str(factura.base_imponible),
            }
            # FAQ 26: IPSI no requiere ClaveRegimen
            if codigo_impuesto != '02':
                detalle['ClaveRegimen'] = clave_regimen
            detalles.append(detalle)
        else:
            detalle = {
                'Impuesto': codigo_impuesto,  # FAQ 23: Campo obligatorio
                'CalificacionOperacion': 'S1',  # Sujeta y no exenta
                'TipoImpositivo': str(factura.tipo_iva),
                'BaseImponible': str(factura.base_imponible),
                'CuotaRepercutida': str(factura.cuota_iva),
            }
            # FAQ 26: IPSI no requiere ClaveRegimen
            if codigo_impuesto != '02':
                detalle['ClaveRegimen'] = clave_regimen
            detalles.append(detalle)

        return {'DetalleDesglose': detalles}

    def _build_encadenamiento(self, factura) -> dict:
        """
        Build hash chain (Encadenamiento) element.

        Args:
            factura: Factura model instance

        Returns:
            Dictionary with chain linking data
        """
        if not factura.hash_anterior:
            # First invoice in chain
            return {'PrimerRegistro': 'S'}

        # Get previous invoice info
        from ledger.models import Factura
        factura_anterior = Factura.objects.filter(
            elaboradora=factura.elaboradora,
            hash_factura=factura.hash_anterior
        ).first()

        if factura_anterior:
            return {
                'RegistroAnterior': {
                    'IDEmisorFactura': self.config.nif,
                    'NumSerieFactura': factura_anterior.numero_completo,
                    'FechaExpedicionFactura': factura_anterior.fecha_emision.strftime('%Y-%m-%d'),
                    'Huella': factura_anterior.hash_factura,
                }
            }

        # Fallback to first record if previous not found
        return {'PrimerRegistro': 'S'}

    def _build_sistema_informatico(self) -> dict:
        """
        Build software system identification (SistemaInformatico) element.

        Returns:
            Dictionary with software system data
        """
        return {
            'NombreRazon': 'AEGISfor',
            'NIF': getattr(settings, 'AEGISFOR_NIF', 'B99999999'),  # Developer NIF
            'NombreSistemaInformatico': 'AEGISfor LEDGER',
            'IdSistemaInformatico': 'AEGISFOR-LEDGER-001',
            'Version': '1.0',
            'NumeroInstalacion': '001',
            # FAQ 4: Indicador de múltiples obligados tributarios
            # 'S' si el sistema gestiona facturas de múltiples OT
            # AEGISfor siempre gestiona un único OT por instalación
            'IndicadorMultiplesOT': 'N',
        }

    def _calcular_huella_aeat(self, factura) -> str:
        """
        Calculate hash (Huella) according to AEAT specifications.

        The hash input follows AEAT's exact format specification:
        IDEmisorFactura=X&NumSerieFactura=X&FechaExpedicionFactura=X&...

        Args:
            factura: Factura model instance

        Returns:
            Base64-encoded SHA-256 hash
        """
        # Build hash input string according to AEAT specification
        # Date format: dd-mm-yyyy
        fecha_str = factura.fecha_emision.strftime('%d-%m-%Y')

        # Timestamp format: ISO 8601 with timezone
        timestamp = timezone.now().strftime('%Y-%m-%dT%H:%M:%S+01:00')

        # Build canonical string
        parts = [
            f"IDEmisorFactura={self.config.nif}",
            f"NumSerieFactura={factura.numero_completo}",
            f"FechaExpedicionFactura={fecha_str}",
            f"TipoFactura=F1",  # Standard invoice
            f"CuotaTotal={factura.cuota_iva:.2f}",
            f"ImporteTotal={factura.total_factura:.2f}",
            f"Huella={factura.hash_anterior or ''}",
            f"FechaHoraHusoGenRegistro={timestamp}",
        ]

        hash_input = '&'.join(parts)

        # Calculate SHA-256 and encode as Base64
        hash_bytes = hashlib.sha256(hash_input.encode('utf-8')).digest()
        huella = base64.b64encode(hash_bytes).decode('utf-8')

        return huella

    def _build_registro_alta(self, factura) -> dict:
        """
        Build invoice registration record (RegistroAlta) element.

        Args:
            factura: Factura model instance

        Returns:
            Dictionary with complete registration data
        """
        timestamp = timezone.now().strftime('%Y-%m-%dT%H:%M:%S+01:00')
        huella = self._calcular_huella_aeat(factura)

        registro = {
            'IDFactura': self._build_id_factura(factura),
            'NombreRazonEmisor': self.config.razon_social,
            'TipoFactura': 'F1',  # Factura completa
            'DescripcionOperacion': f'Servicios de elaboración - Periodo {factura.periodo_desde} a {factura.periodo_hasta}',
            'Desglose': self._build_desglose(factura),
            'CuotaTotal': str(factura.cuota_iva),
            'ImporteTotal': str(factura.total_factura),
            'Encadenamiento': self._build_encadenamiento(factura),
            'SistemaInformatico': self._build_sistema_informatico(),
            'FechaHoraHusoGenRegistro': timestamp,
            'Huella': huella,
        }

        # FAQ 17: Campos para subsanación de registros rechazados
        if getattr(factura, 'es_subsanacion', False):
            registro['Subsanacion'] = 'S'
            if getattr(factura, 'rechazo_previo', False):
                # 'X' indica que el registro original fue rechazado por AEAT
                registro['RechazoPrevio'] = 'X'

        return registro

    def _simulate_response(self, factura) -> AEATResponse:
        """
        Generate simulated AEAT response for testing.

        Validates the invoice data and returns a realistic response
        without making any network calls.

        Args:
            factura: Factura model instance

        Returns:
            AEATResponse with simulated success
        """
        import uuid

        # Validate invoice data
        errors = []

        if not factura.elaboradora:
            errors.append({'codigo': 'VAL001', 'descripcion': 'Falta elaboradora'})
        if not factura.dispensadora:
            errors.append({'codigo': 'VAL002', 'descripcion': 'Falta dispensadora'})
        if not factura.lineas.exists():
            errors.append({'codigo': 'VAL003', 'descripcion': 'Factura sin líneas'})
        if not factura.hash_factura:
            errors.append({'codigo': 'VAL004', 'descripcion': 'Falta hash VERI*FACTU'})

        if errors:
            logger.warning(
                "[SIMULATION] Invoice %s validation failed: %s",
                factura.numero_completo,
                errors
            )
            return AEATResponse(
                success=False,
                estado='Incorrecto',
                errores=errors,
            )

        # Generate simulated CSV (Código Seguro de Verificación)
        # Real CSVs are 16 alphanumeric characters
        simulated_csv = f"SIM{uuid.uuid4().hex[:13].upper()}"

        logger.info(
            "[SIMULATION] Invoice %s would be sent to AEAT. Simulated CSV: %s",
            factura.numero_completo,
            simulated_csv
        )

        # Log what would be sent (for debugging)
        registro_alta = self._build_registro_alta(factura)
        logger.debug(
            "[SIMULATION] RegistroAlta data: NIF=%s, Factura=%s, Total=%s",
            registro_alta.get('IDFactura', {}).get('IDEmisorFactura'),
            registro_alta.get('IDFactura', {}).get('NumSerieFactura'),
            registro_alta.get('ImporteTotal'),
        )

        return AEATResponse(
            success=True,
            csv=simulated_csv,
            estado='Correcto',
            errores=None,
            raw_response={'simulated': True, 'environment': 'simulation'},
        )

    def enviar_factura(self, factura) -> AEATResponse:
        """
        Send invoice to AEAT VERI*FACTU system.

        Args:
            factura: Factura model instance

        Returns:
            AEATResponse with result
        """
        logger.info(
            "Sending invoice %s to AEAT (%s)",
            factura.numero_completo,
            self.environment
        )

        # Handle simulation mode
        if self.environment == 'simulation':
            return self._simulate_response(factura)

        try:
            client = self._get_client()

            # Build request
            request_data = {
                'Cabecera': self._build_cabecera(),
                'RegistroFactura': {
                    'RegistroAlta': self._build_registro_alta(factura),
                }
            }

            # Call SOAP service
            # The actual operation name depends on the WSDL
            service = client.service
            response = service.RegFactuSistemaFacturacion(**request_data)

            # Parse response
            return self._parse_response(response)

        except Exception as e:
            logger.exception(
                "Error sending invoice %s to AEAT: %s",
                factura.numero_completo,
                str(e)
            )
            return AEATResponse(
                success=False,
                estado='Error',
                errores=[{'codigo': 'LOCAL', 'descripcion': str(e)}],
            )

    def enviar_facturas_lote(self, facturas: List) -> AEATResponse:
        """
        Send multiple invoices to AEAT in a single request.

        Args:
            facturas: List of Factura model instances

        Returns:
            AEATResponse with result
        """
        logger.info(
            "Sending batch of %d invoices to AEAT (%s)",
            len(facturas),
            self.environment
        )

        # Handle simulation mode - process each invoice
        if self.environment == 'simulation':
            all_success = True
            all_errors = []
            csvs = []

            for factura in facturas:
                response = self._simulate_response(factura)
                if not response.success:
                    all_success = False
                    all_errors.extend(response.errores or [])
                else:
                    csvs.append(response.csv)

            return AEATResponse(
                success=all_success,
                csv=','.join(csvs) if csvs else None,
                estado='Correcto' if all_success else 'ParcialmenteCorrecto',
                errores=all_errors if all_errors else None,
                raw_response={'simulated': True, 'count': len(facturas)},
            )

        try:
            client = self._get_client()

            # Build request with multiple invoices
            registros = [
                {'RegistroAlta': self._build_registro_alta(f)}
                for f in facturas
            ]

            request_data = {
                'Cabecera': self._build_cabecera(),
                'RegistroFactura': registros,
            }

            # Call SOAP service
            service = client.service
            response = service.RegFactuSistemaFacturacion(**request_data)

            return self._parse_response(response)

        except Exception as e:
            logger.exception(
                "Error sending batch to AEAT: %s",
                str(e)
            )
            return AEATResponse(
                success=False,
                estado='Error',
                errores=[{'codigo': 'LOCAL', 'descripcion': str(e)}],
            )

    def anular_factura(self, factura, motivo: str = None) -> AEATResponse:
        """
        Cancel a previously submitted invoice.

        Args:
            factura: Factura model instance
            motivo: Cancellation reason

        Returns:
            AEATResponse with result
        """
        logger.info(
            "Cancelling invoice %s in AEAT (%s)",
            factura.numero_completo,
            self.environment
        )

        try:
            client = self._get_client()

            request_data = {
                'Cabecera': self._build_cabecera(),
                'RegistroFactura': {
                    'RegistroBaja': {
                        'IDFactura': self._build_id_factura(factura),
                        'SistemaInformatico': self._build_sistema_informatico(),
                        'FechaHoraHusoGenRegistro': timezone.now().strftime('%Y-%m-%dT%H:%M:%S+01:00'),
                    }
                }
            }

            service = client.service
            response = service.AnuFactuSistemaFacturacion(**request_data)

            return self._parse_response(response)

        except Exception as e:
            logger.exception(
                "Error cancelling invoice %s in AEAT: %s",
                factura.numero_completo,
                str(e)
            )
            return AEATResponse(
                success=False,
                estado='Error',
                errores=[{'codigo': 'LOCAL', 'descripcion': str(e)}],
            )

    def consultar_factura(self, factura) -> AEATResponse:
        """
        Query status of a submitted invoice.

        Args:
            factura: Factura model instance

        Returns:
            AEATResponse with query result
        """
        logger.info(
            "Querying invoice %s in AEAT (%s)",
            factura.numero_completo,
            self.environment
        )

        try:
            client = self._get_client()

            request_data = {
                'Cabecera': self._build_cabecera(),
                'FiltroConsulta': {
                    'IDFactura': self._build_id_factura(factura),
                }
            }

            service = client.service
            response = service.ConsultaLRFacturasEmitidas(**request_data)

            return self._parse_response(response)

        except Exception as e:
            logger.exception(
                "Error querying invoice %s in AEAT: %s",
                factura.numero_completo,
                str(e)
            )
            return AEATResponse(
                success=False,
                estado='Error',
                errores=[{'codigo': 'LOCAL', 'descripcion': str(e)}],
            )

    def _parse_response(self, response) -> AEATResponse:
        """
        Parse SOAP response from AEAT.

        Args:
            response: zeep response object

        Returns:
            AEATResponse with parsed data
        """
        try:
            # Extract common fields
            csv = getattr(response, 'CSV', None)
            estado = getattr(response, 'EstadoEnvio', None)

            # Check for errors in response lines
            errores = []
            respuesta_linea = getattr(response, 'RespuestaLinea', [])
            if respuesta_linea:
                if not isinstance(respuesta_linea, list):
                    respuesta_linea = [respuesta_linea]

                for linea in respuesta_linea:
                    estado_registro = getattr(linea, 'EstadoRegistro', None)
                    if estado_registro and estado_registro != 'Correcto':
                        errores.append({
                            'codigo': getattr(linea, 'CodigoErrorRegistro', ''),
                            'descripcion': getattr(linea, 'DescripcionErrorRegistro', ''),
                        })

            success = estado in ('Correcto', 'AceptadoConErrores')

            logger.info(
                "AEAT response: estado=%s, CSV=%s, errors=%d",
                estado,
                csv,
                len(errores)
            )

            return AEATResponse(
                success=success,
                csv=csv,
                estado=estado,
                errores=errores if errores else None,
                raw_response=response,
            )

        except Exception as e:
            logger.exception("Error parsing AEAT response: %s", str(e))
            return AEATResponse(
                success=False,
                estado='ParseError',
                errores=[{'codigo': 'PARSE', 'descripcion': str(e)}],
                raw_response=response,
            )

    def validar_configuracion(self) -> List[str]:
        """
        Validate fiscal configuration for AEAT submission.

        Validates both common fields and certificate-specific configuration
        based on the selected authentication method.

        Returns:
            List of validation errors (empty if valid)
        """
        errors = []

        # Common validations
        if not self.config.nif:
            errors.append("NIF/CIF no configurado")

        if not self.config.razon_social:
            errors.append("Razón social no configurada")

        # Certificate-specific validations
        tipo_cert = getattr(self.config, 'tipo_certificado', 'archivo')

        if tipo_cert == 'pkcs11':
            # PKCS#11 validations
            module_path = self.config.pkcs11_module
            if not module_path:
                errors.append("Módulo PKCS#11 no configurado")
            elif not Path(module_path).exists():
                errors.append(f"Módulo PKCS#11 no encontrado: {module_path}")

            # Check if card reader is available (optional check)
            try:
                import pkcs11
                lib = pkcs11.lib(module_path)
                slots = lib.get_slots(token_present=True)
                if not slots:
                    errors.append("No se detecta tarjeta inteligente en el lector")
            except ImportError:
                errors.append("Librería python-pkcs11 no instalada")
            except Exception as e:
                errors.append(f"Error accediendo al lector de tarjetas: {e}")
        else:
            # P12/PFX file validations
            if not self.config.certificado_digital:
                errors.append("Certificado digital no configurado")
            elif not Path(self.config.certificado_digital.path).exists():
                errors.append("Archivo de certificado no encontrado")

            if self.config.certificado_digital and not self.config.password_certificado:
                errors.append("Contraseña del certificado no configurada")

        return errors


def enviar_factura_aeat(factura, environment: str = None) -> AEATResponse:
    """
    Convenience function to send a single invoice to AEAT.

    Args:
        factura: Factura model instance
        environment: 'testing' or 'production'

    Returns:
        AEATResponse with result
    """
    from ledger.models import ConfiguracionFiscal

    config = ConfiguracionFiscal.objects.filter(
        farmacia=factura.elaboradora
    ).first()

    if not config:
        return AEATResponse(
            success=False,
            estado='Error',
            errores=[{'codigo': 'CONFIG', 'descripcion': 'Sin configuración fiscal'}],
        )

    service = AEATService(config, environment)
    return service.enviar_factura(factura)
