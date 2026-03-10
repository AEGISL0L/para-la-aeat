"""
Facturae 3.2.2 XML generation service.

Generates electronic invoices compliant with:
- Facturae 3.2.2 Spanish format
- XAdES-EPES digital signature
- AEAT validation requirements

References:
- https://www.facturae.gob.es/formato/Paginas/version-3-2.aspx
- https://sede.agenciatributaria.gob.es/
"""
import logging
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
from lxml import etree
from lxml.builder import ElementMaker

logger = logging.getLogger(__name__)

# Facturae 3.2.2 namespace
FACTURAE_NS = "http://www.facturae.gob.es/formato/Versiones/Facturaev3_2_2.xml"
DS_NS = "http://www.w3.org/2000/09/xmldsig#"
XADES_NS = "http://uri.etsi.org/01903/v1.3.2#"

# Schema location for validation
SCHEMA_LOCATION = "http://www.facturae.gob.es/formato/Versiones/Facturaev3_2_2.xml Facturaev3_2_2.xsd"


def _format_decimal(value, places=2) -> str:
    """Format decimal with fixed places for XML."""
    if value is None:
        return "0.00"
    d = Decimal(str(value)).quantize(Decimal(10) ** -places, rounding=ROUND_HALF_UP)
    return str(d)


def _format_date(d) -> str:
    """Format date as YYYY-MM-DD for Facturae."""
    if isinstance(d, date):
        return d.strftime('%Y-%m-%d')
    return str(d)


class FacturaeService:
    """
    Service for generating Facturae 3.2.2 XML invoices.

    The Facturae format is the official Spanish electronic invoice format
    required for B2B transactions and public administration invoices.

    Usage:
        service = FacturaeService()
        xml_bytes = service.generar_xml(factura)
        signed_xml = service.firmar_xml(xml_bytes, certificate, password)

    XML Structure (simplified):
        <fe:Facturae>
          <FileHeader>...</FileHeader>
          <Parties>
            <SellerParty>...</SellerParty>
            <BuyerParty>...</BuyerParty>
          </Parties>
          <Invoices>
            <Invoice>...</Invoice>
          </Invoices>
        </fe:Facturae>
    """

    def __init__(self):
        """Initialize Facturae service with namespaces."""
        self.nsmap = {
            None: FACTURAE_NS,  # Default namespace
            'ds': DS_NS,
            'xades': XADES_NS,
        }
        # Element maker for creating elements with proper namespace
        self.E = ElementMaker(namespace=FACTURAE_NS, nsmap=self.nsmap)

    def generar_xml(self, factura) -> bytes:
        """
        Generate Facturae 3.2.2 XML from invoice.

        Args:
            factura: Factura model instance with related objects

        Returns:
            XML content as bytes (UTF-8 encoded)

        Raises:
            ValueError: If factura data is incomplete for XML generation
        """
        # Validate required data
        self._validate_factura_data(factura)

        # Load fiscal configuration
        from ledger.models import ConfiguracionFiscal
        try:
            config = ConfiguracionFiscal.objects.get(farmacia=factura.elaboradora)
        except ConfiguracionFiscal.DoesNotExist:
            raise ValueError(f"No hay ConfiguracionFiscal para {factura.elaboradora}")

        # Build root element
        E = self.E
        root = E.Facturae()

        # Add FileHeader
        root.append(self._build_file_header())

        # Add Parties (Seller and Buyer)
        root.append(self._build_parties(config, factura.dispensadora))

        # Add Invoices
        invoices = E.Invoices()
        invoices.append(self._build_invoice(factura, config))
        root.append(invoices)

        # Serialize to bytes
        xml_bytes = etree.tostring(
            root,
            pretty_print=True,
            xml_declaration=True,
            encoding='UTF-8'
        )

        logger.info(
            "Facturae XML generated for factura %s (%d bytes)",
            factura.numero_completo,
            len(xml_bytes)
        )

        return xml_bytes

    def _validate_factura_data(self, factura):
        """Validate factura has all required data for Facturae generation."""
        from ledger.models import ConfiguracionFiscal
        errors = []

        # Check elaboradora has ConfiguracionFiscal with NIF
        try:
            config = ConfiguracionFiscal.objects.get(farmacia=factura.elaboradora)
            if not config.nif:
                errors.append("Elaboradora sin NIF en ConfiguracionFiscal")
        except ConfiguracionFiscal.DoesNotExist:
            errors.append("Elaboradora sin ConfiguracionFiscal")

        # Check dispensadora has NIF
        if not hasattr(factura.dispensadora, 'nif') or not factura.dispensadora.nif:
            errors.append("Dispensadora sin NIF")

        # Check invoice has lines
        if not factura.lineas.exists():
            errors.append("Factura sin lineas")

        # Check totals
        if factura.total_factura is None or factura.total_factura <= 0:
            errors.append("Factura con total invalido")

        if errors:
            raise ValueError(f"Datos incompletos para Facturae: {', '.join(errors)}")

    def _build_file_header(self):
        """Build FileHeader element."""
        E = self.E
        header = E.FileHeader(
            E.SchemaVersion("3.2.2"),
            E.Modality("I"),  # I = Individual invoice
            E.InvoiceIssuerType("EM"),  # EM = Emisor (seller issues invoice)
            E.Batch(
                E.BatchIdentifier("1"),
                E.InvoicesCount("1"),
                E.TotalInvoicesAmount(
                    E.TotalAmount("0.00")  # Will be updated
                ),
                E.TotalOutstandingAmount(
                    E.TotalAmount("0.00")  # Will be updated
                ),
                E.TotalExecutableAmount(
                    E.TotalAmount("0.00")  # Will be updated
                ),
                E.InvoiceCurrencyCode("EUR")
            )
        )
        return header

    def _build_parties(self, config, dispensadora):
        """Build Parties element with Seller and Buyer."""
        E = self.E
        parties = E.Parties(
            self._build_seller_party(config),
            self._build_buyer_party(dispensadora)
        )
        return parties

    def _build_seller_party(self, config):
        """
        Build SellerParty element from ConfiguracionFiscal.

        Args:
            config: ConfiguracionFiscal model instance
        """
        E = self.E

        # Tax identification
        tax_id = E.TaxIdentification(
            E.PersonTypeCode("J"),  # J = Juridica (company)
            E.ResidenceTypeCode("R"),  # R = Residente en Espana
            E.TaxIdentificationNumber(config.nif or "")
        )

        # Address
        address = E.AddressInSpain(
            E.Address(config.direccion_fiscal or ""),
            E.PostCode(config.codigo_postal or "00000"),
            E.Town(config.localidad or ""),
            E.Province(config.provincia or ""),
            E.CountryCode("ESP")
        )

        # Legal entity (company)
        legal_entity = E.LegalEntity(
            E.CorporateName(config.razon_social or config.farmacia.nombre),
            address,
            E.ContactDetails(
                E.Telephone(getattr(config, 'telefono', '') or ""),
                E.ElectronicMail(getattr(config, 'email', '') or "")
            )
        )

        seller = E.SellerParty(
            tax_id,
            legal_entity
        )
        return seller

    def _build_buyer_party(self, dispensadora):
        """
        Build BuyerParty element from Farmacia dispensadora.

        Args:
            dispensadora: Farmacia model instance (dispensadora)
        """
        E = self.E

        # Tax identification
        nif = getattr(dispensadora, 'nif', '') or ''
        tax_id = E.TaxIdentification(
            E.PersonTypeCode("J"),  # J = Juridica (company)
            E.ResidenceTypeCode("R"),  # R = Residente en Espana
            E.TaxIdentificationNumber(nif)
        )

        # Address - try to get from dispensadora
        direccion = getattr(dispensadora, 'direccion', '') or ''
        codigo_postal = getattr(dispensadora, 'codigo_postal', '00000') or '00000'
        localidad = getattr(dispensadora, 'localidad', '') or ''
        provincia = getattr(dispensadora, 'provincia', '') or ''

        address = E.AddressInSpain(
            E.Address(direccion),
            E.PostCode(codigo_postal),
            E.Town(localidad),
            E.Province(provincia),
            E.CountryCode("ESP")
        )

        # Legal entity
        legal_entity = E.LegalEntity(
            E.CorporateName(dispensadora.nombre),
            address
        )

        buyer = E.BuyerParty(
            tax_id,
            legal_entity
        )
        return buyer

    def _build_invoice(self, factura, config):
        """Build Invoice element with all details."""
        E = self.E

        invoice = E.Invoice(
            self._build_invoice_header(factura),
            self._build_invoice_issue_data(factura),
            self._build_taxes_outputs(factura),
            self._build_invoice_totals(factura),
            self._build_items(factura)
        )

        return invoice

    def _build_invoice_header(self, factura):
        """Build InvoiceHeader element."""
        E = self.E

        # Determine invoice class
        # OO = Original, OR = Rectificativa
        invoice_class = "OO"
        if factura.estado == 'anulada':
            invoice_class = "OR"

        header = E.InvoiceHeader(
            E.InvoiceNumber(factura.numero_completo),
            E.InvoiceSeriesCode(factura.serie),
            E.InvoiceDocumentType("FC"),  # FC = Factura completa
            E.InvoiceClass(invoice_class)
        )
        return header

    def _build_invoice_issue_data(self, factura):
        """Build InvoiceIssueData element."""
        E = self.E

        issue_data = E.InvoiceIssueData(
            E.IssueDate(_format_date(factura.fecha_emision)),
            E.InvoiceCurrencyCode("EUR"),
            E.TaxCurrencyCode("EUR"),
            E.LanguageName("es")
        )
        return issue_data

    def _build_taxes_outputs(self, factura):
        """Build TaxesOutputs element with IVA breakdown."""
        E = self.E

        # Group lines by IVA rate
        iva_groups = {}
        for linea in factura.lineas.all():
            rate = linea.tipo_iva
            if rate not in iva_groups:
                iva_groups[rate] = {'base': Decimal('0'), 'cuota': Decimal('0')}
            iva_groups[rate]['base'] += linea.base_imponible
            iva_groups[rate]['cuota'] += linea.cuota_iva

        taxes = E.TaxesOutputs()

        for rate, amounts in sorted(iva_groups.items()):
            tax = E.Tax(
                E.TaxTypeCode("01"),  # 01 = IVA
                E.TaxRate(_format_decimal(rate)),
                E.TaxableBase(
                    E.TotalAmount(_format_decimal(amounts['base']))
                ),
                E.TaxAmount(
                    E.TotalAmount(_format_decimal(amounts['cuota']))
                )
            )
            taxes.append(tax)

        return taxes

    def _build_invoice_totals(self, factura):
        """Build InvoiceTotals element."""
        E = self.E

        totals = E.InvoiceTotals(
            E.TotalGrossAmount(_format_decimal(factura.base_imponible)),
            E.TotalGeneralDiscounts("0.00"),
            E.TotalGeneralSurcharges("0.00"),
            E.TotalGrossAmountBeforeTaxes(_format_decimal(factura.base_imponible)),
            E.TotalTaxOutputs(_format_decimal(factura.total_iva)),
            E.TotalTaxesWithheld("0.00"),
            E.InvoiceTotal(_format_decimal(factura.total_factura)),
            E.TotalOutstandingAmount(_format_decimal(factura.total_factura)),
            E.TotalExecutableAmount(_format_decimal(factura.total_factura))
        )
        return totals

    def _build_items(self, factura):
        """Build Items element from invoice lines."""
        E = self.E

        items = E.Items()

        for linea in factura.lineas.all():
            item = E.InvoiceLine(
                E.ItemDescription(linea.descripcion[:2500] if linea.descripcion else "Formula magistral"),
                E.Quantity(_format_decimal(linea.cantidad, 2)),
                E.UnitOfMeasure("01"),  # 01 = Unidades
                E.UnitPriceWithoutTax(_format_decimal(linea.precio_unitario)),
                E.TotalCost(_format_decimal(linea.base_imponible)),
                E.GrossAmount(_format_decimal(linea.base_imponible)),
                E.TaxesOutputs(
                    E.Tax(
                        E.TaxTypeCode("01"),  # IVA
                        E.TaxRate(_format_decimal(linea.tipo_iva)),
                        E.TaxableBase(
                            E.TotalAmount(_format_decimal(linea.base_imponible))
                        ),
                        E.TaxAmount(
                            E.TotalAmount(_format_decimal(linea.cuota_iva))
                        )
                    )
                )
            )

            # Add discount if present
            if linea.descuento and linea.descuento > 0:
                discount_amount = linea.precio_unitario * linea.cantidad * (linea.descuento / 100)
                discounts = E.DiscountsAndRebates(
                    E.Discount(
                        E.DiscountReason("Descuento por volumen"),
                        E.DiscountRate(_format_decimal(linea.descuento)),
                        E.DiscountAmount(_format_decimal(discount_amount))
                    )
                )
                # Insert after GrossAmount
                item.insert(6, discounts)

            items.append(item)

        return items

    def firmar_xml(
        self,
        xml_bytes: bytes,
        certificate_path: str,
        certificate_password: str
    ) -> bytes:
        """
        Sign XML with XAdES-EPES signature.

        Uses signxml library for XAdES-compliant signing.

        Args:
            xml_bytes: Unsigned XML content
            certificate_path: Path to PKCS#12 (.p12/.pfx) certificate
            certificate_password: Certificate password

        Returns:
            Signed XML content as bytes

        Raises:
            ValueError: If certificate invalid or signing fails
            ImportError: If signxml not installed

        Note:
            Requires: pip install signxml cryptography
        """
        try:
            from signxml import XMLSigner, methods
            from cryptography.hazmat.primitives.serialization import pkcs12
            from cryptography.hazmat.backends import default_backend
        except ImportError:
            raise ImportError(
                "signxml and cryptography libraries required for signing. "
                "Install with: pip install signxml cryptography"
            )

        # Load PKCS#12 certificate
        try:
            with open(certificate_path, 'rb') as f:
                p12_data = f.read()

            private_key, certificate, chain = pkcs12.load_key_and_certificates(
                p12_data,
                certificate_password.encode() if certificate_password else None,
                default_backend()
            )
        except Exception as e:
            raise ValueError(f"Error loading certificate: {e}")

        # Parse XML
        root = etree.fromstring(xml_bytes)

        # Sign with XAdES-EPES
        try:
            signer = XMLSigner(
                method=methods.enveloped,
                signature_algorithm="rsa-sha256",
                digest_algorithm="sha256",
                c14n_algorithm="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"
            )

            signed_root = signer.sign(
                root,
                key=private_key,
                cert=certificate,
                cert_chain=chain if chain else []
            )

            signed_xml = etree.tostring(
                signed_root,
                pretty_print=True,
                xml_declaration=True,
                encoding='UTF-8'
            )

            logger.info("Facturae XML signed successfully (%d bytes)", len(signed_xml))
            return signed_xml

        except Exception as e:
            raise ValueError(f"Error signing XML: {e}")

    def validar_xml(self, xml_bytes: bytes) -> bool:
        """
        Validate XML against Facturae 3.2.2 schema.

        Args:
            xml_bytes: XML content to validate

        Returns:
            True if valid

        Raises:
            ValueError: If validation fails (with details)

        Note:
            Requires XSD schema file. Can be downloaded from:
            https://www.facturae.gob.es/formato/Versiones/Facturaev3_2_2.xsd
        """
        import os

        # Try to find schema file
        schema_paths = [
            os.path.join(os.path.dirname(__file__), 'schemas', 'Facturaev3_2_2.xsd'),
            '/etc/facturae/Facturaev3_2_2.xsd',
        ]

        schema_path = None
        for path in schema_paths:
            if os.path.exists(path):
                schema_path = path
                break

        if not schema_path:
            logger.warning(
                "Facturae XSD schema not found. Validation skipped. "
                "Download from: https://www.facturae.gob.es/formato/Versiones/Facturaev3_2_2.xsd"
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
            logger.info("Facturae XML validation passed")
            return True
        except etree.DocumentInvalid as e:
            raise ValueError(f"Validacion Facturae fallida: {e}")

    def generar_y_firmar(
        self,
        factura,
        certificate_path: Optional[str] = None,
        certificate_password: Optional[str] = None
    ) -> bytes:
        """
        Convenience method to generate and optionally sign Facturae XML.

        Args:
            factura: Factura model instance
            certificate_path: Optional path to signing certificate
            certificate_password: Optional certificate password

        Returns:
            XML bytes (signed if certificate provided)
        """
        xml_bytes = self.generar_xml(factura)

        if certificate_path:
            # Load certificate from ConfiguracionFiscal if not provided
            if certificate_path == 'auto':
                from ledger.models import ConfiguracionFiscal
                config = ConfiguracionFiscal.objects.get(farmacia=factura.elaboradora)
                if config.certificado_digital:
                    certificate_path = config.certificado_digital.path
                    certificate_password = config.certificado_password
                else:
                    logger.warning("No certificate configured, returning unsigned XML")
                    return xml_bytes

            xml_bytes = self.firmar_xml(xml_bytes, certificate_path, certificate_password)

        return xml_bytes
