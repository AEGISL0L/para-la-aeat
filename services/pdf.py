"""
Invoice PDF generation service.

Generates professional PDF invoices with:
- Company branding
- VERI*FACTU QR code
- Proper Spanish fiscal format

Uses ReportLab for PDF generation.
"""
import logging
from decimal import Decimal
from io import BytesIO
from typing import Optional

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm, cm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image
)

logger = logging.getLogger(__name__)


class PdfService:
    """
    Service for generating invoice PDFs.

    Usage:
        service = PdfService()
        pdf_bytes = service.generar_factura_pdf(factura)
    """

    def __init__(self):
        """Initialize PDF service with styles."""
        self.styles = getSampleStyleSheet()
        self._setup_custom_styles()

    def _setup_custom_styles(self):
        """Configure custom paragraph styles."""
        self.styles.add(ParagraphStyle(
            name='InvoiceTitle',
            parent=self.styles['Heading1'],
            fontSize=20,
            spaceAfter=6*mm,
            alignment=TA_CENTER,
        ))
        self.styles.add(ParagraphStyle(
            name='CompanyName',
            parent=self.styles['Normal'],
            fontSize=14,
            fontName='Helvetica-Bold',
            spaceAfter=2*mm,
        ))
        self.styles.add(ParagraphStyle(
            name='CompanyInfo',
            parent=self.styles['Normal'],
            fontSize=9,
            spaceAfter=1*mm,
        ))
        self.styles.add(ParagraphStyle(
            name='SectionHeader',
            parent=self.styles['Normal'],
            fontSize=11,
            fontName='Helvetica-Bold',
            spaceBefore=4*mm,
            spaceAfter=2*mm,
        ))
        self.styles.add(ParagraphStyle(
            name='Footer',
            parent=self.styles['Normal'],
            fontSize=8,
            textColor=colors.gray,
            alignment=TA_CENTER,
        ))
        self.styles.add(ParagraphStyle(
            name='TotalLabel',
            parent=self.styles['Normal'],
            fontSize=10,
            fontName='Helvetica-Bold',
            alignment=TA_RIGHT,
        ))
        self.styles.add(ParagraphStyle(
            name='TotalValue',
            parent=self.styles['Normal'],
            fontSize=12,
            fontName='Helvetica-Bold',
            alignment=TA_RIGHT,
        ))

    def generar_factura_pdf(self, factura) -> bytes:
        """
        Generate PDF for invoice.

        Args:
            factura: Factura model instance

        Returns:
            PDF content as bytes
        """
        buffer = BytesIO()

        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            leftMargin=15*mm,
            rightMargin=15*mm,
            topMargin=15*mm,
            bottomMargin=20*mm,
        )

        # Build document content
        elements = []

        # Header: Emisor data
        elements.extend(self._build_header(factura))

        # Invoice number and dates
        elements.extend(self._build_invoice_info(factura))

        # Client (dispensadora) data
        elements.extend(self._build_client_info(factura))

        # Line items table
        elements.extend(self._build_lines_table(factura))

        # Totals
        elements.extend(self._build_totals(factura))

        # Footer: QR code and VERI*FACTU info
        elements.extend(self._build_footer(factura))

        # Build PDF
        doc.build(elements)
        pdf_bytes = buffer.getvalue()
        buffer.close()

        logger.info(
            "Generated PDF for factura %s: %d bytes",
            factura.numero_completo, len(pdf_bytes)
        )

        return pdf_bytes

    def _build_header(self, factura) -> list:
        """Build header section with elaboradora info."""
        elements = []

        # Try to get fiscal config for complete data
        config = getattr(factura.elaboradora, 'configuracion_fiscal', None)

        if config:
            company_name = config.razon_social
            company_nif = config.nif
            company_address = config.direccion_fiscal
            company_locality = f"{config.codigo_postal} {config.localidad}"
            company_province = config.provincia
        else:
            company_name = factura.elaboradora.nombre
            company_nif = factura.elaboradora.nif or ''
            company_address = factura.elaboradora.direccion or ''
            company_locality = ''
            company_province = ''

        # Company name
        elements.append(Paragraph(company_name, self.styles['CompanyName']))

        # Company details
        if company_nif:
            elements.append(Paragraph(f"NIF: {company_nif}", self.styles['CompanyInfo']))
        if company_address:
            elements.append(Paragraph(company_address, self.styles['CompanyInfo']))
        if company_locality:
            elements.append(Paragraph(company_locality, self.styles['CompanyInfo']))
        if company_province:
            elements.append(Paragraph(company_province, self.styles['CompanyInfo']))

        elements.append(Spacer(1, 8*mm))

        return elements

    def _build_invoice_info(self, factura) -> list:
        """Build invoice identification section."""
        elements = []

        # Invoice title
        elements.append(Paragraph(f"FACTURA {factura.numero_completo}", self.styles['InvoiceTitle']))

        # Dates table
        info_data = [
            ['Fecha de emision:', factura.fecha_emision.strftime('%d/%m/%Y')],
            ['Fecha de vencimiento:', factura.fecha_vencimiento.strftime('%d/%m/%Y')],
            ['Periodo facturado:', f"{factura.periodo_desde.strftime('%d/%m/%Y')} - {factura.periodo_hasta.strftime('%d/%m/%Y')}"],
        ]

        info_table = Table(info_data, colWidths=[50*mm, 60*mm])
        info_table.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 9),
            ('ALIGN', (0, 0), (0, -1), 'RIGHT'),
            ('ALIGN', (1, 0), (1, -1), 'LEFT'),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 2),
        ]))

        elements.append(info_table)
        elements.append(Spacer(1, 6*mm))

        return elements

    def _build_client_info(self, factura) -> list:
        """Build client (dispensadora) information section."""
        elements = []

        elements.append(Paragraph("DATOS DEL CLIENTE", self.styles['SectionHeader']))

        disp = factura.dispensadora
        client_lines = [
            disp.nombre,
        ]
        if disp.nif:
            client_lines.append(f"NIF: {disp.nif}")
        if disp.direccion:
            client_lines.append(disp.direccion)

        for line in client_lines:
            elements.append(Paragraph(line, self.styles['CompanyInfo']))

        elements.append(Spacer(1, 6*mm))

        return elements

    def _build_lines_table(self, factura) -> list:
        """Build line items table."""
        elements = []

        elements.append(Paragraph("DETALLE", self.styles['SectionHeader']))

        # Table header
        header = ['#', 'Descripcion', 'Cant.', 'P. Unit.', 'Dto.%', 'Base', 'IVA%', 'Total']

        # Table data
        data = [header]
        for linea in factura.lineas.all().order_by('orden'):
            # Truncate description if too long
            desc = linea.descripcion
            if len(desc) > 50:
                desc = desc[:47] + '...'

            row = [
                str(linea.orden),
                desc,
                self._format_decimal(linea.cantidad, 0),
                self._format_currency(linea.precio_unitario),
                self._format_decimal(linea.descuento, 0) if linea.descuento > 0 else '-',
                self._format_currency(linea.base_imponible),
                self._format_decimal(linea.tipo_iva, 0),
                self._format_currency(linea.total_linea),
            ]
            data.append(row)

        # Column widths (total ~180mm for A4 with margins)
        col_widths = [8*mm, 70*mm, 12*mm, 18*mm, 12*mm, 20*mm, 15*mm, 20*mm]

        table = Table(data, colWidths=col_widths, repeatRows=1)
        table.setStyle(TableStyle([
            # Header style
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1F2937')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 0), 9),
            ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
            # Data rows
            ('FONTSIZE', (0, 1), (-1, -1), 8),
            ('ALIGN', (0, 1), (0, -1), 'CENTER'),  # #
            ('ALIGN', (1, 1), (1, -1), 'LEFT'),    # Description
            ('ALIGN', (2, 1), (-1, -1), 'RIGHT'),  # Numbers
            # Grid
            ('GRID', (0, 0), (-1, -1), 0.5, colors.gray),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F9FAFB')]),
            # Padding
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ('LEFTPADDING', (0, 0), (-1, -1), 3),
            ('RIGHTPADDING', (0, 0), (-1, -1), 3),
        ]))

        elements.append(table)
        elements.append(Spacer(1, 6*mm))

        return elements

    def _build_totals(self, factura) -> list:
        """Build totals section."""
        elements = []

        totals_data = [
            ['Base imponible:', self._format_currency(factura.base_imponible)],
            ['IVA:', self._format_currency(factura.total_iva)],
            ['TOTAL:', self._format_currency(factura.total_factura)],
        ]

        totals_table = Table(totals_data, colWidths=[130*mm, 30*mm])
        totals_table.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 1), 10),
            ('FONTSIZE', (0, 2), (-1, 2), 12),
            ('ALIGN', (0, 0), (-1, -1), 'RIGHT'),
            ('LINEABOVE', (0, 2), (-1, 2), 1, colors.black),
            ('TOPPADDING', (0, 2), (-1, 2), 4),
            ('BACKGROUND', (0, 2), (-1, 2), colors.HexColor('#E5E7EB')),
        ]))

        elements.append(totals_table)
        elements.append(Spacer(1, 10*mm))

        return elements

    def _is_verifactu_enabled(self, factura) -> bool:
        """Check if VERI*FACTU is enabled for the factura's elaboradora."""
        config = getattr(factura.elaboradora, 'configuracion_fiscal', None)
        if config:
            return config.verifactu_habilitado
        # Default to True if no config exists
        return True

    def _build_footer(self, factura) -> list:
        """Build footer with QR code and legal text."""
        elements = []

        # Determine VERI*FACTU mode
        verifactu_enabled = self._is_verifactu_enabled(factura)

        # QR Code generation - different validation for each mode
        if factura.codigo_qr:
            qr_data = factura.codigo_qr
            qr_valid = False

            if verifactu_enabled:
                # VERI*FACTU mode: Validate as AEAT URL
                if qr_data.startswith('https://'):
                    qr_valid = True
                else:
                    logger.warning(
                        "Invalid QR data format for factura %s: must be HTTPS URL",
                        factura.numero_completo
                    )
            else:
                # No-VERI*FACTU mode: JSON format is valid
                if qr_data.startswith('{'):
                    qr_valid = True
                else:
                    logger.warning(
                        "Invalid QR data format for factura %s in No-VERI*FACTU mode",
                        factura.numero_completo
                    )

            if qr_valid:
                try:
                    qr_image = self._generate_qr_image(factura)
                    if qr_image:
                        qr_title = "Codigo QR VERI*FACTU" if verifactu_enabled else "Codigo QR de verificacion local"
                        elements.append(Paragraph(qr_title, self.styles['SectionHeader']))

                        # QR image centered
                        qr_img = Image(qr_image, width=30*mm, height=30*mm)
                        qr_table = Table([[qr_img]], colWidths=[180*mm])
                        qr_table.setStyle(TableStyle([
                            ('ALIGN', (0, 0), (0, 0), 'CENTER'),
                        ]))
                        elements.append(qr_table)
                        elements.append(Spacer(1, 4*mm))
                except Exception as e:
                    logger.warning("Could not generate QR for PDF: %s", e)

        # Legal notice - different text based on mode
        if verifactu_enabled:
            elements.append(Paragraph(
                "FACTURA VERIFICABLE EN LA SEDE ELECTRONICA DE LA AEAT",
                self.styles['Footer']
            ))
        else:
            # No-VERI*FACTU notice (required by D.2 of LEDGER_PLAN)
            elements.append(Paragraph(
                "FACTURA NO VERIFICABLE - No enviada al sistema VERI*FACTU de la AEAT",
                self.styles['Footer']
            ))

        # Hash info (truncated) - shown in both modes
        if factura.hash_factura:
            elements.append(Paragraph(
                f"Hash: {factura.hash_factura[:32]}...",
                self.styles['Footer']
            ))

        # Observations
        if factura.observaciones:
            elements.append(Spacer(1, 4*mm))
            elements.append(Paragraph("Observaciones:", self.styles['SectionHeader']))
            elements.append(Paragraph(factura.observaciones, self.styles['Normal']))

        return elements

    def _generate_qr_image(self, factura) -> Optional[BytesIO]:
        """Generate QR code image as BytesIO."""
        try:
            import qrcode
            from io import BytesIO

            qr = qrcode.QRCode(
                version=1,
                error_correction=qrcode.constants.ERROR_CORRECT_L,
                box_size=10,
                border=4,
            )
            qr.add_data(factura.codigo_qr)
            qr.make(fit=True)

            img = qr.make_image(fill_color="black", back_color="white")
            buffer = BytesIO()
            img.save(buffer, format='PNG')
            buffer.seek(0)
            return buffer
        except ImportError:
            logger.warning("qrcode library not available")
            return None
        except Exception as e:
            logger.error("Error generating QR: %s", e)
            return None

    def _format_currency(self, value: Decimal) -> str:
        """Format decimal as currency string."""
        return f"{value:,.2f} EUR".replace(',', 'X').replace('.', ',').replace('X', '.')

    def _format_decimal(self, value: Decimal, decimals: int = 2) -> str:
        """Format decimal with Spanish locale."""
        if decimals == 0:
            return str(int(value))
        format_str = f"{{:,.{decimals}f}}"
        return format_str.format(value).replace(',', 'X').replace('.', ',').replace('X', '.')

    def generar_remesa_pdf(self, remesa) -> bytes:
        """
        Generate PDF summary for SEPA remittance.

        Args:
            remesa: RemesaSEPA model instance

        Returns:
            PDF content as bytes
        """
        buffer = BytesIO()

        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            leftMargin=15*mm,
            rightMargin=15*mm,
            topMargin=15*mm,
            bottomMargin=20*mm,
        )

        elements = []

        # Title
        elements.append(Paragraph(f"REMESA SEPA: {remesa.referencia}", self.styles['InvoiceTitle']))
        elements.append(Spacer(1, 10*mm))

        # Info
        info_data = [
            ['Fecha de creacion:', remesa.fecha_creacion.strftime('%d/%m/%Y')],
            ['Fecha de cobro:', remesa.fecha_cobro.strftime('%d/%m/%Y')],
            ['Numero de operaciones:', str(remesa.num_operaciones)],
            ['Importe total:', self._format_currency(remesa.importe_total)],
            ['Estado:', remesa.get_estado_display()],
        ]

        info_table = Table(info_data, colWidths=[50*mm, 80*mm])
        info_table.setStyle(TableStyle([
            ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 10),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        elements.append(info_table)

        # Operations table
        if remesa.operaciones.exists():
            elements.append(Spacer(1, 10*mm))
            elements.append(Paragraph("OPERACIONES", self.styles['SectionHeader']))

            header = ['Factura', 'Mandato', 'Importe', 'Estado']
            data = [header]

            for op in remesa.operaciones.all():
                row = [
                    op.factura.numero_completo,
                    op.referencia_mandato,
                    self._format_currency(op.importe),
                    'Cobrada' if op.cobrada else 'Pendiente',
                ]
                data.append(row)

            col_widths = [40*mm, 50*mm, 40*mm, 30*mm]
            table = Table(data, colWidths=col_widths, repeatRows=1)
            table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1F2937')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, -1), 9),
                ('ALIGN', (2, 1), (2, -1), 'RIGHT'),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.gray),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F9FAFB')]),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ]))
            elements.append(table)

        doc.build(elements)
        pdf_bytes = buffer.getvalue()
        buffer.close()

        return pdf_bytes

    def _get_qr_base64(self, factura) -> str:
        """
        Get QR code as base64 for embedding in HTML.

        Args:
            factura: Factura model instance

        Returns:
            Base64-encoded PNG string
        """
        from ledger.services.verifactu import VerifactuService
        import base64

        service = VerifactuService(factura.elaboradora)
        qr_bytes = service.generar_qr_image(factura)
        return base64.b64encode(qr_bytes).decode('utf-8')
