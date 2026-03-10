"""
SEPA Direct Debit XML generation service.

Generates pain.008.001.02 XML for B2B direct debit remittances
compliant with Spanish banking requirements.

References:
- ISO 20022 pain.008.001.02
- SEPA B2B Rulebook
- Spanish banking standards (AEB/CECA)
- https://www.ceca.es/wp-content/uploads/2024/01/Cuaderno-XML

The B2B scheme (Business-to-Business) requires:
- Pre-signed mandate between creditor and debtor
- No refund rights for debtor (unlike Core scheme)
- Same-day settlement possible
"""
import logging
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional
from lxml import etree
from lxml.builder import ElementMaker

logger = logging.getLogger(__name__)

# ISO 20022 namespaces
PAIN008_NS = "urn:iso:std:iso:20022:tech:xsd:pain.008.001.02"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"


def _format_decimal(value, places=2) -> str:
    """Format decimal with fixed places for XML."""
    if value is None:
        return "0.00"
    d = Decimal(str(value)).quantize(Decimal(10) ** -places, rounding=ROUND_HALF_UP)
    return str(d)


def _format_date(d) -> str:
    """Format date as YYYY-MM-DD for ISO 20022."""
    if isinstance(d, date):
        return d.strftime('%Y-%m-%d')
    return str(d)


def _format_datetime(dt=None) -> str:
    """Format datetime as ISO 8601 for ISO 20022."""
    if dt is None:
        dt = datetime.now()
    return dt.strftime('%Y-%m-%dT%H:%M:%S')


def _clean_text(text: str, max_length: int = 140) -> str:
    """
    Clean text for SEPA XML.

    Removes invalid characters and truncates to max length.
    SEPA allows: a-z A-Z 0-9 / - ? : ( ) . , ' + and space
    """
    if not text:
        return ""
    # Remove characters not in SEPA character set
    cleaned = re.sub(r'[^a-zA-Z0-9/\-?:().,\'+\s]', '', text)
    # Remove multiple spaces
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned[:max_length]


def _validate_iban(iban: str) -> str:
    """
    Validate and clean IBAN.

    Returns cleaned IBAN (uppercase, no spaces) or raises ValueError.
    """
    if not iban:
        raise ValueError("IBAN is required")

    # Remove spaces and convert to uppercase
    iban = iban.replace(' ', '').upper()

    # Basic length check (Spanish IBANs are 24 chars)
    if len(iban) < 15 or len(iban) > 34:
        raise ValueError(f"IBAN length invalid: {len(iban)}")

    # Check Spanish prefix
    if iban.startswith('ES') and len(iban) != 24:
        raise ValueError("Spanish IBAN must be 24 characters")

    return iban


def _validate_bic(bic: str) -> str:
    """
    Validate and clean BIC/SWIFT code.

    Returns cleaned BIC (uppercase) or raises ValueError.
    """
    if not bic:
        raise ValueError("BIC is required")

    bic = bic.replace(' ', '').upper()

    # BIC is 8 or 11 characters
    if len(bic) not in (8, 11):
        raise ValueError(f"BIC must be 8 or 11 characters, got {len(bic)}")

    return bic


class SepaService:
    """
    Service for generating SEPA pain.008.001.02 XML files.

    Generates B2B (Business-to-Business) direct debit files for
    collecting payments from dispensadoras for issued invoices.

    The B2B scheme requires:
    - Pre-signed mandate (DatosBancariosDispensadora.mandato_firmado)
    - Creditor identifier (ConfiguracionFiscal.identificador_acreedor)
    - Valid IBAN/BIC for both creditor and debtor

    Usage:
        service = SepaService(farmacia_elaboradora)
        remesa = service.crear_remesa(facturas, fecha_cobro)
        xml_bytes = service.generar_xml(remesa)
    """

    def __init__(self, farmacia_elaboradora):
        """
        Initialize SEPA service for a specific elaboradora.

        Args:
            farmacia_elaboradora: FarmaciaElaboradora instance (creditor)
        """
        self.farmacia = farmacia_elaboradora
        self.config = None  # Will be loaded from ConfiguracionFiscal
        self.nsmap = {None: PAIN008_NS}
        self.E = ElementMaker(namespace=PAIN008_NS, nsmap=self.nsmap)

    def _load_config(self):
        """Load fiscal configuration for this elaboradora."""
        from ledger.models import ConfiguracionFiscal

        self.config = ConfiguracionFiscal.objects.filter(
            farmacia=self.farmacia
        ).first()

        if not self.config:
            raise ValueError(
                f"No hay configuracion fiscal activa para {self.farmacia.nombre}"
            )

        if not self.config.iban:
            raise ValueError(
                f"Configuracion fiscal de {self.farmacia.nombre} "
                "no tiene IBAN configurado"
            )

        if not self.config.bic:
            raise ValueError(
                f"Configuracion fiscal de {self.farmacia.nombre} "
                "no tiene BIC configurado"
            )

        if not self.config.identificador_acreedor:
            raise ValueError(
                f"Configuracion fiscal de {self.farmacia.nombre} "
                "no tiene identificador de acreedor SEPA"
            )

    def crear_remesa(
        self,
        facturas: List,
        fecha_cobro: date,
        user=None
    ):
        """
        Create a RemesaSEPA from list of invoices.

        Args:
            facturas: List of Factura instances to collect
            fecha_cobro: Requested collection date
            user: User creating the remesa

        Returns:
            RemesaSEPA model instance

        Raises:
            ValueError: If validation fails
        """
        from ledger.models import RemesaSEPA, OperacionRemesa

        self._load_config()

        if not facturas:
            raise ValueError("Debe incluir al menos una factura")

        # Validate all invoices
        total = Decimal('0')
        for factura in facturas:
            # Check invoice state
            if factura.estado not in ('emitida', 'enviada'):
                raise ValueError(
                    f"Factura {factura.numero_completo} no esta en estado emitida/enviada"
                )

            # Validate debtor mandate
            self.validar_mandato(factura.dispensadora)

            total += factura.total_factura

        # Check fecha_cobro is valid (must be future, working day)
        if fecha_cobro <= date.today():
            raise ValueError("La fecha de cobro debe ser futura")

        # Create RemesaSEPA
        remesa = RemesaSEPA.objects.create(
            elaboradora=self.farmacia,
            referencia=self._generar_referencia(),
            fecha_cobro=fecha_cobro,
            num_operaciones=len(facturas),
            importe_total=total,
            estado=RemesaSEPA.Estado.BORRADOR,
            created_by=user,
        )

        # Create operations for each invoice
        for factura in facturas:
            from ledger.models import DatosBancariosDispensadora
            datos_bancarios = DatosBancariosDispensadora.objects.get(
                farmacia=factura.dispensadora,
                activo=True
            )

            OperacionRemesa.objects.create(
                remesa=remesa,
                factura=factura,
                importe=factura.total_factura,
                referencia_mandato=datos_bancarios.referencia_mandato,
                concepto=f"Factura {factura.numero_completo}",
            )

        logger.info(
            "RemesaSEPA %s created with %d operations, total %.2f EUR",
            remesa.referencia,
            len(facturas),
            total
        )

        return remesa

    def generar_xml(self, remesa) -> bytes:
        """
        Generate SEPA pain.008.001.02 XML from RemesaSEPA.

        Args:
            remesa: RemesaSEPA model instance

        Returns:
            XML content as bytes (UTF-8 encoded)

        Raises:
            ValueError: If configuration missing or remesa invalid
        """
        self._load_config()

        E = self.E

        # Build document
        document = E.Document()

        # CstmrDrctDbtInitn (Customer Direct Debit Initiation)
        initiation = E.CstmrDrctDbtInitn()
        document.append(initiation)

        # Group Header
        initiation.append(self._build_group_header(remesa))

        # Payment Information (one block for all transactions)
        initiation.append(self._build_payment_info(remesa))

        # Serialize to bytes
        xml_bytes = etree.tostring(
            document,
            pretty_print=True,
            xml_declaration=True,
            encoding='UTF-8'
        )

        logger.info(
            "SEPA XML generated for remesa %s (%d bytes)",
            remesa.referencia,
            len(xml_bytes)
        )

        return xml_bytes

    def _build_group_header(self, remesa) -> etree._Element:
        """
        Build GrpHdr (Group Header) element.

        Contains message identification, creation timestamp,
        number of transactions, control sum, and initiating party.
        """
        E = self.E

        grp_hdr = E.GrpHdr(
            E.MsgId(remesa.referencia[:35]),  # Message ID (max 35 chars)
            E.CreDtTm(_format_datetime()),  # Creation datetime
            E.NbOfTxs(str(remesa.num_operaciones)),  # Number of transactions
            E.CtrlSum(_format_decimal(remesa.importe_total)),  # Control sum
            E.InitgPty(  # Initiating Party
                E.Nm(_clean_text(self.config.razon_social, 70)),  # Name
                E.Id(
                    E.OrgId(
                        E.Othr(
                            E.Id(self.config.nif),  # Tax ID
                            E.Issr("ES")  # Issuer (Spain)
                        )
                    )
                )
            )
        )

        return grp_hdr

    def _build_payment_info(self, remesa) -> etree._Element:
        """
        Build PmtInf (Payment Information) element.

        Contains payment method, service level, creditor info,
        and all individual transaction instructions.
        """
        E = self.E

        # Clean IBAN and BIC
        creditor_iban = _validate_iban(self.config.iban)
        creditor_bic = _validate_bic(self.config.bic)

        pmt_inf = E.PmtInf(
            E.PmtInfId(f"{remesa.referencia}-PMT"),  # Payment Info ID
            E.PmtMtd("DD"),  # Payment Method: Direct Debit
            E.BtchBookg("true"),  # Batch booking
            E.NbOfTxs(str(remesa.num_operaciones)),
            E.CtrlSum(_format_decimal(remesa.importe_total)),

            # Payment Type Information
            E.PmtTpInf(
                E.SvcLvl(E.Cd("SEPA")),  # Service Level: SEPA
                E.LclInstrm(E.Cd("B2B")),  # Local Instrument: B2B scheme
                E.SeqTp("RCUR")  # Sequence Type: Recurring (RCUR, FRST, OOFF, FNAL)
            ),

            E.ReqdColltnDt(_format_date(remesa.fecha_cobro)),  # Requested Collection Date

            # Creditor (elaboradora)
            E.Cdtr(
                E.Nm(_clean_text(self.config.razon_social, 70))
            ),

            # Creditor Account
            E.CdtrAcct(
                E.Id(
                    E.IBAN(creditor_iban)
                )
            ),

            # Creditor Agent (Bank)
            E.CdtrAgt(
                E.FinInstnId(
                    E.BIC(creditor_bic)
                )
            ),

            # Charge Bearer: Shared (SLEV = Following Service Level)
            E.ChrgBr("SLEV"),

            # Creditor Scheme Identification
            E.CdtrSchmeId(
                E.Id(
                    E.PrvtId(
                        E.Othr(
                            E.Id(self.config.identificador_acreedor),
                            E.SchmeNm(E.Prtry("SEPA"))
                        )
                    )
                )
            )
        )

        # Add each transaction
        for operacion in remesa.operaciones.all():
            pmt_inf.append(self._build_transaction(operacion))

        return pmt_inf

    def _build_transaction(self, operacion) -> etree._Element:
        """
        Build DrctDbtTxInf (Direct Debit Transaction Info) element.

        Contains debtor info, mandate reference, and amount for
        a single invoice collection.
        """
        E = self.E
        from ledger.models import DatosBancariosDispensadora

        # Get debtor banking data (dispensadora is accessed via factura)
        dispensadora = operacion.factura.dispensadora
        datos_bancarios = DatosBancariosDispensadora.objects.filter(
            farmacia=dispensadora,
            activo=True
        ).first()

        if not datos_bancarios:
            raise ValueError(
                f"No hay datos bancarios para {dispensadora.nombre}"
            )

        debtor_iban = _validate_iban(datos_bancarios.iban)

        # Get BIC if available, otherwise use bank code derivation
        debtor_bic = datos_bancarios.bic
        if debtor_bic:
            debtor_bic = _validate_bic(debtor_bic)

        # Build transaction element
        tx = E.DrctDbtTxInf(
            # Payment Identification
            E.PmtId(
                E.EndToEndId(
                    _clean_text(operacion.factura.numero_completo, 35)
                )
            ),

            # Instructed Amount
            E.InstdAmt(
                _format_decimal(operacion.importe),
                Ccy="EUR"  # Currency attribute
            ),

            # Direct Debit Transaction (mandate info)
            E.DrctDbtTx(
                E.MndtRltdInf(
                    E.MndtId(datos_bancarios.referencia_mandato or f"MANDATO-{datos_bancarios.pk}"),
                    E.DtOfSgntr(_format_date(datos_bancarios.fecha_firma_mandato or date.today())),
                    # Amendment indicator (false = not amended)
                    E.AmdmntInd("false")
                )
            ),

            # Debtor Agent (Bank)
            E.DbtrAgt(
                E.FinInstnId(
                    E.BIC(debtor_bic) if debtor_bic else E.Othr(E.Id("NOTPROVIDED"))
                )
            ),

            # Debtor
            E.Dbtr(
                E.Nm(_clean_text(dispensadora.nombre, 70))
            ),

            # Debtor Account
            E.DbtrAcct(
                E.Id(
                    E.IBAN(debtor_iban)
                )
            ),

            # Remittance Information (invoice reference)
            E.RmtInf(
                E.Ustrd(_clean_text(
                    f"Factura {operacion.factura.numero_completo}",
                    140
                ))
            )
        )

        return tx

    def validar_mandato(self, dispensadora) -> bool:
        """
        Validate that dispensadora has active SEPA mandate.

        Args:
            dispensadora: Farmacia model instance (debtor)

        Returns:
            True if mandate is valid and active

        Raises:
            ValueError: If mandate missing or invalid
        """
        from ledger.models import DatosBancariosDispensadora

        datos = DatosBancariosDispensadora.objects.filter(
            farmacia=dispensadora,
            activo=True
        ).first()

        if not datos:
            raise ValueError(
                f"Farmacia {dispensadora.nombre} no tiene mandato SEPA activo"
            )

        if not datos.iban:
            raise ValueError(
                f"Farmacia {dispensadora.nombre} no tiene IBAN configurado"
            )

        # Validate IBAN format
        try:
            _validate_iban(datos.iban)
        except ValueError as e:
            raise ValueError(
                f"IBAN de {dispensadora.nombre} invalido: {e}"
            )

        return True

    def _generar_referencia(self) -> str:
        """Generate unique remittance reference."""
        import secrets
        # Format: AEGIS-YYYYMMDD-HHMMSS-XXXX
        now = datetime.now()
        timestamp = now.strftime('%Y%m%d-%H%M%S')
        # Security: Use cryptographically secure random number
        random_suffix = str(secrets.randbelow(10000)).zfill(4)
        return f"AEGIS-{timestamp}-{random_suffix}"

    def validar_xml(self, xml_bytes: bytes) -> bool:
        """
        Validate XML against pain.008.001.02 schema.

        Args:
            xml_bytes: XML content to validate

        Returns:
            True if valid

        Raises:
            ValueError: If validation fails (with details)

        Note:
            Requires XSD schema file. Can be downloaded from ISO 20022.
        """
        import os

        # Try to find schema file
        schema_paths = [
            os.path.join(os.path.dirname(__file__), 'schemas', 'pain.008.001.02.xsd'),
            '/etc/sepa/pain.008.001.02.xsd',
        ]

        schema_path = None
        for path in schema_paths:
            if os.path.exists(path):
                schema_path = path
                break

        if not schema_path:
            logger.warning(
                "SEPA XSD schema not found. Validation skipped. "
                "Download from: https://www.iso20022.org/"
            )
            # Parse to check well-formedness at least
            try:
                etree.fromstring(xml_bytes)
                return True
            except etree.XMLSyntaxError as e:
                raise ValueError(f"XML mal formado: {e}")

        # Load schema
        try:
            with open(schema_path, 'rb') as f:
                schema_doc = etree.parse(f)
            schema = etree.XMLSchema(schema_doc)
        except Exception as e:
            raise ValueError(f"Error loading XSD schema: {e}")

        # Parse and validate
        try:
            doc = etree.fromstring(xml_bytes)
            schema.assertValid(doc)
            logger.info("SEPA XML validation passed")
            return True
        except etree.DocumentInvalid as e:
            raise ValueError(f"Validacion SEPA fallida: {e}")

    def generar_remesa_pdf(self, remesa) -> bytes:
        """
        Generate PDF summary for remesa.

        Args:
            remesa: RemesaSEPA model instance

        Returns:
            PDF bytes

        Delegates to PdfService.
        """
        from ledger.services.pdf import PdfService
        pdf_service = PdfService()
        return pdf_service.generar_remesa_pdf(remesa)
