"""
VERI*FACTU compliance service.

Implements Spanish anti-fraud requirements from Ley 11/2021:
- SHA-256 hash chain for invoice integrity
- QR code generation for verification
- Immutable event logging

References:
- Real Decreto 1007/2023 (VERI*FACTU requirements)
- https://sede.agenciatributaria.gob.es/
"""
import hashlib
import json
import logging
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)


class VerifactuService:
    """
    Service for VERI*FACTU compliance.

    Ensures invoice integrity through:
    1. SHA-256 hash of invoice data
    2. Chain linking (each hash includes previous hash)
    3. QR code with verification URL
    4. Immutable event log

    Usage:
        service = VerifactuService(farmacia_elaboradora)
        hash_value = service.calcular_hash(factura)
        qr_data = service.generar_qr(factura)
    """

    def __init__(self, farmacia_elaboradora):
        """
        Initialize service for a specific elaboradora.

        Args:
            farmacia_elaboradora: Farmacia model instance
        """
        self.farmacia = farmacia_elaboradora

    def calcular_hash(self, factura, hash_anterior: Optional[str] = None) -> str:
        """
        Calculate SHA-256 hash for invoice (VERI*FACTU compliant).

        Hash includes:
        - NIF emisor
        - Número factura
        - Fecha emisión
        - Total factura
        - Hash anterior (chain link)

        Args:
            factura: Factura model instance
            hash_anterior: Previous invoice hash for chain linking

        Returns:
            Hexadecimal hash string (64 chars)
        """
        # Build canonical data string for hashing
        # Order matters for reproducibility
        data = {
            'nif_emisor': factura.elaboradora.nif if hasattr(factura.elaboradora, 'nif') else '',
            'numero_factura': factura.numero_completo,
            'fecha_emision': factura.fecha_emision.isoformat(),
            'total': str(factura.total_factura),
            'hash_anterior': hash_anterior or '',
        }

        # Serialize to JSON with sorted keys for consistency
        canonical = json.dumps(data, sort_keys=True, separators=(',', ':'))

        # SHA-256 hash
        hash_bytes = hashlib.sha256(canonical.encode('utf-8')).hexdigest()

        logger.info(
            "VERI*FACTU hash calculated for factura %s: %s",
            factura.numero_completo,
            hash_bytes[:16] + '...'
        )

        return hash_bytes

    def get_hash_anterior(self) -> Optional[str]:
        """
        Get hash of most recent invoice for chain linking.

        Returns:
            Hash string or None if this is first invoice
        """
        from ledger.models import Factura

        ultima_factura = Factura.objects.filter(
            elaboradora=self.farmacia,
            hash_factura__isnull=False
        ).exclude(hash_factura='').order_by('-fecha_emision', '-id').first()

        if ultima_factura:
            return ultima_factura.hash_factura

        return None

    def is_verifactu_enabled(self) -> bool:
        """
        Check if VERI*FACTU is enabled for this elaboradora.

        Returns:
            True if VERI*FACTU is enabled, False otherwise
        """
        config = getattr(self.farmacia, 'configuracion_fiscal', None)
        if config:
            return config.verifactu_habilitado
        # Default to True if no config exists
        return True

    def verificar_encadenamiento_previo(self) -> tuple:
        """
        Verifica que el último RF está correctamente encadenado
        antes de generar uno nuevo.

        Según FAQ 15:
        1. Verificar hash del RF anterior existe y es válido
        2. Verificar integridad de la cadena

        IMPORTANTE: Esta verificación es informativa. Según FAQ 15,
        las anomalías de encadenamiento NUNCA deben interrumpir la
        facturación. Solo se registra el evento y se continúa.

        Returns:
            tuple: (es_valido: bool, mensaje_error: Optional[str])
                - (True, None) si el encadenamiento es correcto
                - (False, mensaje) si hay anomalía (pero NO interrumpe)
        """
        from ledger.models import Factura

        # Obtener las dos últimas facturas con hash
        ultimas = Factura.objects.filter(
            elaboradora=self.farmacia,
            hash_factura__isnull=False
        ).exclude(
            hash_factura=''
        ).order_by('-fecha_emision', '-id')[:2]

        if ultimas.count() < 2:
            # Primera o segunda factura - no hay cadena previa que verificar
            return (True, None)

        ultima = ultimas[0]
        penultima = ultimas[1]

        # Verificar que hash_anterior de la última coincide con hash de la penúltima
        if ultima.hash_anterior != penultima.hash_factura:
            mensaje = (
                f"Anomalía de encadenamiento detectada: "
                f"Factura {ultima.numero_completo} tiene hash_anterior={ultima.hash_anterior[:16]}... "
                f"pero factura anterior {penultima.numero_completo} tiene hash={penultima.hash_factura[:16]}..."
            )
            logger.warning(mensaje)

            # Registrar evento de anomalía (pero NO interrumpir)
            self.registrar_evento(
                tipo_evento='ANOMALIA_ENCADENAMIENTO',
                modelo='Factura',
                objeto_id=str(ultima.id),
                datos_despues={
                    'factura_actual': ultima.numero_completo,
                    'hash_anterior_esperado': penultima.hash_factura,
                    'hash_anterior_encontrado': ultima.hash_anterior,
                    'factura_anterior': penultima.numero_completo,
                },
            )

            return (False, mensaje)

        return (True, None)

    def generar_qr(self, factura, verificable: Optional[bool] = None) -> str:
        """
        Generate QR code data for invoice verification.

        For VERI*FACTU enabled:
        - QR contains URL to AEAT verification service

        For No-VERI*FACTU mode:
        - QR contains local verification data (hash + basic info)

        Args:
            factura: Factura model instance
            verificable: Override VERI*FACTU mode (None = auto-detect from config)

        Returns:
            QR code content string (URL or local verification string)
        """
        # Determine if VERI*FACTU mode
        if verificable is None:
            verificable = self.is_verifactu_enabled()

        if verificable:
            # AEAT verification URL format
            base_url = "https://www2.agenciatributaria.gob.es/wlpl/VEFC-VCOM/ConsultaFacturas"

            params = {
                'nif': factura.elaboradora.nif if hasattr(factura.elaboradora, 'nif') else '',
                'numfac': factura.numero_completo,
                'fecha': factura.fecha_emision.strftime('%Y%m%d'),
                'total': str(factura.total_factura),
            }

            # Build query string
            query = '&'.join(f"{k}={v}" for k, v in params.items())

            return f"{base_url}?{query}"
        else:
            # No-VERI*FACTU: Local verification QR
            # Contains hash + basic data for offline verification
            return self._generar_qr_no_verifactu(factura)

    def _generar_qr_no_verifactu(self, factura) -> str:
        """
        Generate QR code data for No-VERI*FACTU mode.

        QR contains JSON with:
        - NIF emisor
        - Numero factura
        - Fecha
        - Total
        - Hash de la factura

        This allows local verification without AEAT.

        Args:
            factura: Factura model instance

        Returns:
            JSON string with verification data
        """
        data = {
            'tipo': 'FACTURA_NO_VERIFICABLE',
            'nif': factura.elaboradora.nif if hasattr(factura.elaboradora, 'nif') else '',
            'num': factura.numero_completo,
            'fecha': factura.fecha_emision.strftime('%Y%m%d'),
            'total': str(factura.total_factura),
            'hash': factura.hash_factura[:32] if factura.hash_factura else '',
        }
        return json.dumps(data, separators=(',', ':'))

    def generar_qr_image(self, factura) -> bytes:
        """
        Generate QR code image as PNG bytes.

        Args:
            factura: Factura model instance

        Returns:
            PNG image bytes

        Note:
            Requires qrcode library
        """
        import qrcode
        from io import BytesIO

        qr = qrcode.QRCode(version=1, box_size=10, border=5)
        qr.add_data(self.generar_qr(factura))
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        buffer = BytesIO()
        img.save(buffer, format='PNG')
        return buffer.getvalue()

    def registrar_evento(
        self,
        tipo_evento: str,
        modelo: str,
        objeto_id: str,
        datos_antes: Optional[dict] = None,
        datos_despues: Optional[dict] = None,
        usuario=None,
        ip_address: Optional[str] = None
    ):
        """
        Log immutable event for audit trail.

        Args:
            tipo_evento: Event type (CREACION, MODIFICACION, ANULACION, etc.)
            modelo: Model name ('Factura', 'RemesaSEPA', etc.)
            objeto_id: Object ID
            datos_antes: State before change (for modifications)
            datos_despues: State after change
            usuario: User who performed action
            ip_address: Client IP address
        """
        from ledger.models import RegistroEventoLedger

        # Calculate hash for event integrity
        event_data = {
            'tipo': tipo_evento,
            'modelo': modelo,
            'objeto_id': objeto_id,
            'timestamp': datetime.now().isoformat(),
            'datos': datos_despues or {},
        }
        event_hash = hashlib.sha256(
            json.dumps(event_data, sort_keys=True).encode()
        ).hexdigest()

        # Build description
        descripcion = f"{tipo_evento} {modelo} {objeto_id}"

        # Build JSON data
        datos_json = {
            'tipo_evento': tipo_evento,
            'modelo': modelo,
            'objeto_id': objeto_id,
        }
        if datos_antes:
            datos_json['antes'] = datos_antes
        if datos_despues:
            datos_json['despues'] = datos_despues

        # Security: Limit JSON data size to prevent storage DoS
        json_str = json.dumps(datos_json, sort_keys=True)
        if len(json_str) > 50000:  # Max 50KB per event
            logger.warning(
                "Event data truncated for %s %s: size %d exceeds limit",
                tipo_evento, objeto_id, len(json_str)
            )
            datos_json = {
                'tipo_evento': tipo_evento,
                'modelo': modelo,
                'objeto_id': objeto_id,
                '_truncated': True,
                '_original_size': len(json_str),
            }

        return RegistroEventoLedger.objects.create(
            tipo=tipo_evento[:30],  # Truncate to field max length
            descripcion=descripcion,
            usuario=usuario,
            ip_address=ip_address,
            datos_json=datos_json,
            hash_evento=event_hash,
        )

        logger.info(
            "VERI*FACTU event logged: %s %s %s",
            tipo_evento, modelo, objeto_id
        )
