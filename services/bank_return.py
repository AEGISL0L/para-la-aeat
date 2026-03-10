"""
Bank Return File Processing Service.

Parses bank return files (pain.002 and camt.054) to process SEPA
direct debit rejections and update remesa/factura statuses.

SEPA Rejection Codes:
- AC01: Incorrect account number
- AC04: Closed account
- AC06: Blocked account
- AM04: Insufficient funds
- MS02: Refusal by the debtor
- MD01: No valid mandate
- MD02: Missing mandate information
- RR01: Missing debtor account or identification
- SL01: Due to specific service offered by the creditor agent
"""
import logging
from dataclasses import dataclass
from datetime import date
from typing import List, Optional
from xml.etree import ElementTree as ET

from django.utils import timezone

logger = logging.getLogger(__name__)


# SEPA rejection code descriptions (Spanish)
REJECTION_CODES = {
    'AC01': 'Número de cuenta incorrecto',
    'AC04': 'Cuenta cerrada',
    'AC06': 'Cuenta bloqueada',
    'AM04': 'Fondos insuficientes',
    'AM05': 'Transacción duplicada',
    'BE04': 'Dirección del ordenante incorrecta',
    'BE05': 'Identificación del ordenante incorrecta',
    'MD01': 'Mandato inválido o inexistente',
    'MD02': 'Información del mandato incompleta',
    'MD06': 'Orden de devolución solicitada',
    'MD07': 'Deudor fallecido',
    'MS02': 'Rechazo del deudor',
    'MS03': 'Motivo no especificado',
    'RC01': 'BIC inválido',
    'RR01': 'Cuenta o identificación del deudor ausente',
    'RR02': 'Nombre o dirección del deudor ausente',
    'RR03': 'Nombre o dirección del acreedor ausente',
    'RR04': 'Motivo regulatorio',
    'SL01': 'Servicio específico del banco',
    'TM01': 'Corte de archivos',
    'FOCR': 'Devolución por el banco del deudor',
    'DUPL': 'Pago duplicado',
    'TECH': 'Error técnico',
    'FRAD': 'Sospecha de fraude',
}


@dataclass
class RejectionInfo:
    """Information about a single rejection."""
    end_to_end_id: str  # Our reference to identify the operation
    original_msg_id: str  # Original message ID
    rejection_code: str
    rejection_reason: str
    amount: Optional[float] = None
    rejection_date: Optional[date] = None
    debtor_iban: Optional[str] = None
    debtor_name: Optional[str] = None


class BankReturnService:
    """
    Service for processing bank return files.

    Supported formats:
    - pain.002.001.03: Payment Status Report (rejection notifications)
    - camt.054.001.02: Bank to Customer Debit Credit Notification
    """

    # XML namespaces for SEPA messages
    NAMESPACES = {
        'pain002': 'urn:iso:std:iso:20022:tech:xsd:pain.002.001.03',
        'camt054': 'urn:iso:std:iso:20022:tech:xsd:camt.054.001.02',
    }

    def __init__(self, elaboradora):
        self.elaboradora = elaboradora

    def detect_format(self, xml_content: bytes) -> Optional[str]:
        """
        Detect the format of the XML file.

        Returns:
            'pain002', 'camt054', or None if unknown
        """
        try:
            root = ET.fromstring(xml_content)
            root_tag = root.tag

            if 'pain.002' in root_tag:
                return 'pain002'
            elif 'camt.054' in root_tag:
                return 'camt054'

            # Check for namespace in child elements
            for child in root:
                if 'pain.002' in child.tag:
                    return 'pain002'
                elif 'camt.054' in child.tag:
                    return 'camt054'

            return None
        except ET.ParseError as e:
            logger.error("Failed to parse XML: %s", e)
            return None

    def parse(self, xml_content: bytes) -> List[RejectionInfo]:
        """
        Parse a bank return file and extract rejections.

        Args:
            xml_content: Raw XML bytes

        Returns:
            List of RejectionInfo objects
        """
        format_type = self.detect_format(xml_content)

        if format_type == 'pain002':
            return self.parse_pain002(xml_content)
        elif format_type == 'camt054':
            return self.parse_camt054(xml_content)
        else:
            raise ValueError("Formato de archivo no reconocido. Use pain.002 o camt.054")

    def parse_pain002(self, xml_content: bytes) -> List[RejectionInfo]:
        """
        Parse a pain.002.001.03 Payment Status Report.

        This format contains rejection/return information for direct debits.
        """
        rejections = []

        try:
            root = ET.fromstring(xml_content)

            # Find namespace - it might vary slightly
            ns = None
            for key, value in self.NAMESPACES.items():
                if value in root.tag or any(value in elem.tag for elem in root.iter()):
                    ns = {'ns': value}
                    break

            if not ns:
                # Try without namespace prefix
                ns = {'ns': ''}

            # Find all transaction information and status elements
            # pain.002 structure: CstmrPmtStsRpt > OrgnlPmtInfAndSts > TxInfAndSts
            for tx_info in root.iter():
                if 'TxInfAndSts' in tx_info.tag:
                    rejection = self._parse_pain002_transaction(tx_info)
                    if rejection:
                        rejections.append(rejection)

        except ET.ParseError as e:
            logger.error("Failed to parse pain.002 XML: %s", e)
            raise ValueError(f"Error al parsear XML pain.002: {e}")

        return rejections

    def _parse_pain002_transaction(self, tx_elem) -> Optional[RejectionInfo]:
        """Parse a single transaction from pain.002."""
        end_to_end_id = None
        orig_msg_id = None
        rejection_code = None
        rejection_reason = None
        amount = None

        for elem in tx_elem.iter():
            tag = elem.tag.split('}')[-1] if '}' in elem.tag else elem.tag

            if tag == 'EndToEndId':
                end_to_end_id = elem.text
            elif tag == 'OrgnlMsgId':
                orig_msg_id = elem.text
            elif tag == 'TxSts':
                # Transaction status - RJCT = rejected
                if elem.text != 'RJCT':
                    return None  # Not a rejection
            elif tag == 'Cd':
                # Get parent to determine if it's the reason code
                # Look for pattern: StsRsnInf > Rsn > Cd
                if rejection_code is None:
                    rejection_code = elem.text
            elif tag == 'AddtlInf':
                rejection_reason = elem.text
            elif tag == 'InstdAmt':
                try:
                    amount = float(elem.text)
                except (ValueError, TypeError):
                    pass

        if end_to_end_id and rejection_code:
            return RejectionInfo(
                end_to_end_id=end_to_end_id,
                original_msg_id=orig_msg_id or '',
                rejection_code=rejection_code,
                rejection_reason=rejection_reason or REJECTION_CODES.get(rejection_code, 'Motivo desconocido'),
                amount=amount,
            )

        return None

    def parse_camt054(self, xml_content: bytes) -> List[RejectionInfo]:
        """
        Parse a camt.054.001.02 Bank to Customer Notification.

        This format contains detailed transaction notifications including
        returns and rejections.
        """
        rejections = []

        try:
            root = ET.fromstring(xml_content)

            # camt.054 structure: BkToCstmrDbtCdtNtfctn > Ntfctn > Ntry > NtryDtls > TxDtls
            for ntry in root.iter():
                if 'Ntry' in ntry.tag:
                    # Check if it's a debit (return) entry
                    cdt_dbt = None
                    for child in ntry:
                        if 'CdtDbtInd' in child.tag:
                            cdt_dbt = child.text

                    # Process return entries (DBIT for returns to creditor)
                    if cdt_dbt == 'DBIT':
                        for tx_dtls in ntry.iter():
                            if 'TxDtls' in tx_dtls.tag:
                                rejection = self._parse_camt054_transaction(tx_dtls)
                                if rejection:
                                    rejections.append(rejection)

        except ET.ParseError as e:
            logger.error("Failed to parse camt.054 XML: %s", e)
            raise ValueError(f"Error al parsear XML camt.054: {e}")

        return rejections

    def _parse_camt054_transaction(self, tx_elem) -> Optional[RejectionInfo]:
        """Parse a single transaction from camt.054."""
        end_to_end_id = None
        orig_msg_id = None
        rejection_code = None
        rejection_reason = None
        amount = None
        debtor_iban = None
        debtor_name = None

        for elem in tx_elem.iter():
            tag = elem.tag.split('}')[-1] if '}' in elem.tag else elem.tag

            if tag == 'EndToEndId':
                end_to_end_id = elem.text
            elif tag == 'MsgId':
                orig_msg_id = elem.text
            elif tag == 'Cd':
                # Reason code
                if rejection_code is None:
                    rejection_code = elem.text
            elif tag == 'AddtlTxInf':
                rejection_reason = elem.text
            elif tag == 'Amt':
                try:
                    amount = float(elem.text)
                except (ValueError, TypeError):
                    pass
            elif tag == 'IBAN':
                if debtor_iban is None:
                    debtor_iban = elem.text
            elif tag == 'Nm':
                if debtor_name is None:
                    debtor_name = elem.text

        if end_to_end_id:
            return RejectionInfo(
                end_to_end_id=end_to_end_id,
                original_msg_id=orig_msg_id or '',
                rejection_code=rejection_code or 'UNKNOWN',
                rejection_reason=rejection_reason or REJECTION_CODES.get(rejection_code, 'Motivo desconocido'),
                amount=amount,
                debtor_iban=debtor_iban,
                debtor_name=debtor_name,
            )

        return None

    def process_rejections(self, rejections: List[RejectionInfo]) -> dict:
        """
        Process a list of rejections and update database records.

        Args:
            rejections: List of RejectionInfo from parse()

        Returns:
            Dict with processing statistics
        """
        from ledger.models import OperacionRemesa, Factura, RemesaSEPA

        stats = {
            'total': len(rejections),
            'matched': 0,
            'updated': 0,
            'not_found': 0,
            'errors': [],
        }

        for rejection in rejections:
            try:
                # Try to find the operation by end_to_end_id
                # Our end_to_end_id format is typically the factura reference (e.g., F-000001)
                # We need to parse it to get serie and numero, or match by concepto
                operacion = None

                # Try matching by concepto which contains the factura reference
                operacion = OperacionRemesa.objects.filter(
                    remesa__elaboradora=self.elaboradora,
                    concepto__icontains=rejection.end_to_end_id
                ).first()

                if not operacion:
                    # Try to parse the end_to_end_id as serie-numero format
                    if '-' in rejection.end_to_end_id:
                        parts = rejection.end_to_end_id.split('-', 1)
                        if len(parts) == 2:
                            try:
                                serie = parts[0]
                                numero = int(parts[1].lstrip('0') or '0')
                                operacion = OperacionRemesa.objects.filter(
                                    remesa__elaboradora=self.elaboradora,
                                    factura__serie=serie,
                                    factura__numero=numero
                                ).first()
                            except ValueError:
                                pass

                if not operacion:
                    stats['not_found'] += 1
                    stats['errors'].append(f"Operación no encontrada: {rejection.end_to_end_id}")
                    continue

                stats['matched'] += 1

                # Update operation with rejection info
                rejection_text = f"{rejection.rejection_code}: {rejection.rejection_reason}"
                if len(rejection_text) > 200:
                    rejection_text = rejection_text[:197] + '...'

                operacion.motivo_rechazo = rejection_text
                operacion.cobrada = False
                operacion.save(update_fields=['motivo_rechazo', 'cobrada'])

                # Update factura status if needed
                factura = operacion.factura
                if factura.estado != Factura.Estado.ANULADA:
                    # Keep as emitida/enviada, don't mark as cobrada
                    pass

                # Update remesa status
                remesa = operacion.remesa
                self._update_remesa_status(remesa)

                stats['updated'] += 1

                logger.info(
                    "Processed rejection for %s: %s",
                    rejection.end_to_end_id, rejection.rejection_code
                )

            except Exception as e:
                logger.error("Error processing rejection %s: %s", rejection.end_to_end_id, e)
                stats['errors'].append(f"Error en {rejection.end_to_end_id}: {str(e)}")

        # Send notifications for processed rejections
        if stats['updated'] > 0:
            self._send_rejection_notifications(rejections[:stats['updated']])

        return stats

    def _update_remesa_status(self, remesa) -> None:
        """Update remesa status based on operation states."""
        from ledger.models import RemesaSEPA

        operaciones = remesa.operaciones.all()
        total = operaciones.count()
        rechazadas = operaciones.filter(motivo_rechazo__isnull=False).exclude(motivo_rechazo='').count()
        cobradas = operaciones.filter(cobrada=True).count()

        if rechazadas == total:
            remesa.estado = RemesaSEPA.Estado.RECHAZADA
        elif rechazadas > 0:
            remesa.estado = RemesaSEPA.Estado.PARCIAL
        elif cobradas == total:
            remesa.estado = RemesaSEPA.Estado.PROCESADA
        else:
            remesa.estado = RemesaSEPA.Estado.ENVIADA

        remesa.save(update_fields=['estado', 'updated_at'])

    def _send_rejection_notifications(self, rejections: List[RejectionInfo]) -> None:
        """Send WebSocket notifications about rejections."""
        try:
            from notifications.services import send_notification_to_farmacia

            # Group rejections for a summary notification
            codes = set(r.rejection_code for r in rejections)
            code_summary = ', '.join(sorted(codes))

            send_notification_to_farmacia(self.elaboradora.id, {
                'type': 'sepa_rechazo',
                'title': 'Rechazos SEPA detectados',
                'body': f'{len(rejections)} operación(es) rechazada(s). Códigos: {code_summary}',
                'sound': True,
                'invasive': len(rejections) >= 3,  # Invasive if many rejections
            })
        except Exception as e:
            logger.warning("Could not send rejection notification: %s", e)
