"""
Management command to send invoices to AEAT via VERI*FACTU.

This command submits pending invoices to the AEAT electronic verification
system (VERI*FACTU) as required by Spanish anti-fraud regulations.

Usage:
    # Send all pending invoices
    python manage.py enviar_aeat

    # Send specific invoice
    python manage.py enviar_aeat --factura 123

    # Dry run (validate without sending)
    python manage.py enviar_aeat --dry-run

    # For specific elaboradora
    python manage.py enviar_aeat --elaboradora 4

    # Use testing environment
    python manage.py enviar_aeat --testing

    # Use simulation mode (no certificate required)
    python manage.py enviar_aeat --simulation

    # Force re-send
    python manage.py enviar_aeat --force

    # Provide PKCS#11 PIN (for DNIe/smart card)
    python manage.py enviar_aeat --pin 1234

    # Retry pending failed submissions with exponential backoff
    python manage.py enviar_aeat --retry-pending

Note:
    Requires valid digital certificate configured in ConfiguracionFiscal
    (except in simulation mode).
    Uses testing environment (prewww1.aeat.es) by default in DEBUG mode.
    Uses production environment (www1.agenciatributaria.gob.es) when DEBUG=False.
    Use --simulation for development/testing without certificate.

    For PKCS#11 (DNIe), you can either:
    - Pass --pin argument
    - Enter PIN when prompted interactively

    Retry backoff delays: 5min, 15min, 60min (max 3 attempts)
"""
import getpass
import logging
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import models
from django.utils import timezone

logger = logging.getLogger(__name__)

# Exponential backoff delays for retries: 5min, 15min, 60min
RETRY_DELAYS = [
    timedelta(minutes=5),
    timedelta(minutes=15),
    timedelta(minutes=60),
]
MAX_RETRY_ATTEMPTS = 3


class Command(BaseCommand):
    help = 'Send invoices to AEAT via VERI*FACTU'

    def add_arguments(self, parser):
        parser.add_argument(
            '--factura',
            type=int,
            help='Send specific invoice ID',
        )
        parser.add_argument(
            '--elaboradora',
            type=int,
            help='Only send for specific elaboradora ID',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Validate invoices without sending to AEAT',
        )
        parser.add_argument(
            '--force',
            action='store_true',
            help='Re-send invoices already marked as sent',
        )
        parser.add_argument(
            '--testing',
            action='store_true',
            help='Use AEAT testing environment (prewww1.aeat.es)',
        )
        parser.add_argument(
            '--production',
            action='store_true',
            help='Use AEAT production environment (www1.agenciatributaria.gob.es)',
        )
        parser.add_argument(
            '--simulation',
            action='store_true',
            help='Use simulation mode (no certificate required, no real connection)',
        )
        parser.add_argument(
            '--pin',
            type=str,
            help='PKCS#11 PIN for smart card authentication (DNIe)',
        )
        parser.add_argument(
            '--retry-pending',
            action='store_true',
            help='Retry failed submissions with exponential backoff (max 3 attempts)',
        )

    def handle(self, *args, **options):
        from solicitudes.models import SiteConfiguration
        from ledger.models import Factura, ConfiguracionFiscal, EnvioAEAT
        from ledger.services.verifactu import VerifactuService
        from ledger.services.aeat import AEATService, set_pkcs11_pin_callback

        # Check if ledger is enabled
        config = SiteConfiguration.get_config()
        if not config.enable_ledger:
            raise CommandError('El modulo ledger no esta habilitado')

        # Handle retry-pending mode
        if options['retry_pending']:
            return self.handle_retry_pending(options)

        # Setup PKCS#11 PIN callback for smart card authentication
        pin_from_args = options.get('pin')

        def get_pin():
            if pin_from_args:
                return pin_from_args
            # Interactive PIN entry
            return getpass.getpass('Introduce el PIN del DNIe: ')

        set_pkcs11_pin_callback(get_pin)

        # Determine environment
        if options['simulation']:
            environment = 'simulation'
        elif options['testing']:
            environment = 'testing'
        elif options['production']:
            environment = 'production'
        else:
            environment = 'testing' if settings.DEBUG else 'production'

        self.stdout.write(f"Entorno AEAT: {environment.upper()}")

        # Build queryset of invoices to send
        facturas = Factura.objects.filter(
            estado__in=[Factura.Estado.EMITIDA, Factura.Estado.ENVIADA]
        )

        if options['factura']:
            facturas = facturas.filter(pk=options['factura'])
        elif not options['force']:
            facturas = facturas.filter(enviada_aeat=False)

        if options['elaboradora']:
            facturas = facturas.filter(elaboradora_id=options['elaboradora'])

        facturas = facturas.select_related('elaboradora', 'dispensadora')

        total_count = facturas.count()
        if total_count == 0:
            self.stdout.write(
                self.style.NOTICE('No hay facturas pendientes de enviar a AEAT')
            )
            return

        self.stdout.write(f"Facturas a procesar: {total_count}")

        success_count = 0
        error_count = 0

        for factura in facturas:
            self.stdout.write(f"\nProcesando: {factura.numero_completo}")

            # Check elaboradora has fiscal config
            try:
                fiscal_config = ConfiguracionFiscal.objects.get(
                    farmacia=factura.elaboradora,
                    activo=True
                )
            except ConfiguracionFiscal.DoesNotExist:
                self.stdout.write(
                    self.style.ERROR(
                        f"  Error: Sin configuracion fiscal"
                    )
                )
                error_count += 1
                continue

            # Validate configuration (skip certificate check for simulation)
            aeat_service = AEATService(fiscal_config, environment)
            validation_errors = aeat_service.validar_configuracion()

            if validation_errors and not options['dry_run']:
                for error in validation_errors:
                    self.stdout.write(
                        self.style.WARNING(f"  Advertencia: {error}")
                    )
                # Certificate only required for real AEAT connections
                if not fiscal_config.certificado_digital and environment != 'simulation':
                    self.stdout.write(
                        self.style.ERROR(
                            f"  Error: Certificado digital requerido para enviar a AEAT"
                        )
                    )
                    error_count += 1
                    continue

            # Verify hash chain integrity
            verifactu_service = VerifactuService(factura.elaboradora)

            if not factura.hash_factura:
                # Calculate hash if missing
                hash_anterior = verifactu_service.get_hash_anterior()
                factura.hash_factura = verifactu_service.calcular_hash(factura, hash_anterior)
                factura.hash_anterior = hash_anterior or ''
                if not options['dry_run']:
                    factura.save(update_fields=['hash_factura', 'hash_anterior'])
                self.stdout.write(
                    f"  Hash calculado: {factura.hash_factura[:16]}..."
                )

            # Validate QR data
            qr_url = verifactu_service.generar_qr(factura)
            self.stdout.write(f"  QR URL: {qr_url[:60]}...")

            if options['dry_run']:
                self.stdout.write(
                    self.style.SUCCESS(
                        f"  [DRY RUN] Validacion completada"
                    )
                )
                success_count += 1
                continue

            # Send to AEAT
            try:
                self.stdout.write(f"  Enviando a AEAT ({environment})...")

                response = aeat_service.enviar_factura(factura)

                if response.success:
                    # Update invoice with AEAT response
                    factura.enviada_aeat = True
                    factura.fecha_envio_aeat = timezone.now()
                    factura.csv_aeat = response.csv or ''
                    factura.save(update_fields=[
                        'enviada_aeat',
                        'fecha_envio_aeat',
                        'csv_aeat'
                    ])

                    # Log event
                    verifactu_service.registrar_evento(
                        tipo_evento='ENVIO_AEAT',
                        modelo='Factura',
                        objeto_id=str(factura.pk),
                        datos_despues={
                            'numero': factura.numero_completo,
                            'hash': factura.hash_factura,
                            'fecha_envio': factura.fecha_envio_aeat.isoformat(),
                            'csv': response.csv,
                            'estado': response.estado,
                            'environment': environment,
                        }
                    )

                    self.stdout.write(
                        self.style.SUCCESS(
                            f"  Enviada correctamente (CSV: {response.csv})"
                        )
                    )
                    success_count += 1

                else:
                    # Log errors
                    error_msgs = []
                    if response.errores:
                        for err in response.errores:
                            error_msgs.append(
                                f"{err.get('codigo', '?')}: {err.get('descripcion', 'Error desconocido')}"
                            )

                    verifactu_service.registrar_evento(
                        tipo_evento='ERROR_AEAT',
                        modelo='Factura',
                        objeto_id=str(factura.pk),
                        datos_despues={
                            'numero': factura.numero_completo,
                            'estado': response.estado,
                            'errores': error_msgs,
                            'environment': environment,
                        }
                    )

                    self.stdout.write(
                        self.style.ERROR(
                            f"  Error: {response.estado}"
                        )
                    )
                    for msg in error_msgs:
                        self.stdout.write(
                            self.style.ERROR(f"    - {msg}")
                        )
                    error_count += 1

            except Exception as e:
                self.stdout.write(
                    self.style.ERROR(f"  Error inesperado: {e}")
                )
                logger.exception(
                    "Error sending invoice %s to AEAT",
                    factura.numero_completo
                )
                error_count += 1

        # Summary
        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(
            self.style.SUCCESS(
                f"Resumen: {success_count} enviadas, {error_count} errores"
            )
        )

        if error_count > 0:
            raise CommandError(
                f'{error_count} facturas no pudieron ser enviadas'
            )

    def handle_retry_pending(self, options):
        """
        Retry failed AEAT submissions with exponential backoff.

        Finds EnvioAEAT records with:
        - estado='error'
        - intentos < MAX_RETRY_ATTEMPTS
        - proximo_reintento <= now() or proximo_reintento is null

        For each, attempts to resend and either:
        - Marks as 'correcto' on success
        - Increments intentos and calculates proximo_reintento on failure
        - Sends WebSocket notification on final failure
        """
        from ledger.models import EnvioAEAT, ConfiguracionFiscal
        from ledger.services.aeat import AEATService

        now = timezone.now()

        # Find retryable submissions
        pendientes = EnvioAEAT.objects.filter(
            estado=EnvioAEAT.Estado.ERROR,
            intentos__lt=MAX_RETRY_ATTEMPTS
        ).filter(
            models.Q(proximo_reintento__isnull=True) |
            models.Q(proximo_reintento__lte=now)
        ).select_related('factura__elaboradora')

        count = pendientes.count()
        if count == 0:
            self.stdout.write(
                self.style.NOTICE('No hay envíos pendientes de reintento')
            )
            return

        self.stdout.write(f"Reintentos pendientes: {count}")

        success_count = 0
        error_count = 0

        for envio in pendientes:
            factura = envio.factura
            self.stdout.write(f"\nReintentando: {factura.numero_completo} (intento {envio.intentos + 1}/{MAX_RETRY_ATTEMPTS})")

            # Get fiscal config for the elaboradora
            try:
                fiscal_config = ConfiguracionFiscal.objects.get(
                    farmacia=factura.elaboradora,
                    activo=True
                )
            except ConfiguracionFiscal.DoesNotExist:
                self.stdout.write(
                    self.style.ERROR(f"  Sin configuración fiscal")
                )
                error_count += 1
                continue

            try:
                # Use the environment from original submission
                environment = envio.entorno or 'simulation'
                service = AEATService(fiscal_config, environment=environment)
                response = service.enviar_factura(factura)

                envio.intentos += 1

                if response.success:
                    # Success! Update everything
                    envio.estado = EnvioAEAT.Estado.CORRECTO
                    envio.csv_aeat = response.csv or ''
                    envio.estado_aeat = response.estado or ''
                    envio.enviado_at = now
                    envio.proximo_reintento = None
                    envio.save()

                    # Update factura
                    factura.enviada_aeat = True
                    factura.fecha_envio_aeat = now
                    factura.csv_aeat = response.csv or ''
                    factura.save(update_fields=['enviada_aeat', 'fecha_envio_aeat', 'csv_aeat'])

                    self.stdout.write(
                        self.style.SUCCESS(f"  Éxito en reintento (CSV: {response.csv})")
                    )
                    success_count += 1

                    # Send success notification
                    self._send_retry_notification(
                        factura.elaboradora_id,
                        factura.numero_completo,
                        success=True
                    )
                else:
                    # Still failing
                    envio.errores_json = response.errores

                    if envio.intentos >= MAX_RETRY_ATTEMPTS:
                        # Max attempts reached, no more retries
                        envio.proximo_reintento = None
                        self.stdout.write(
                            self.style.ERROR(f"  Máximo de reintentos alcanzado")
                        )

                        # Send failure notification
                        self._send_retry_notification(
                            factura.elaboradora_id,
                            factura.numero_completo,
                            success=False,
                            error=response.errores[0].get('descripcion') if response.errores else 'Error desconocido'
                        )
                    else:
                        # Schedule next retry with exponential backoff
                        delay = RETRY_DELAYS[min(envio.intentos - 1, len(RETRY_DELAYS) - 1)]
                        envio.proximo_reintento = now + delay
                        self.stdout.write(
                            self.style.WARNING(
                                f"  Reintento {envio.intentos}/{MAX_RETRY_ATTEMPTS} fallido. "
                                f"Próximo reintento en {delay}"
                            )
                        )

                    envio.save()
                    error_count += 1

            except Exception as e:
                self.stdout.write(
                    self.style.ERROR(f"  Error inesperado: {e}")
                )
                logger.exception("Error retrying invoice %s", factura.numero_completo)

                envio.intentos += 1
                envio.errores_json = [{'codigo': 'LOCAL', 'descripcion': str(e)}]

                if envio.intentos >= MAX_RETRY_ATTEMPTS:
                    envio.proximo_reintento = None
                    self._send_retry_notification(
                        factura.elaboradora_id,
                        factura.numero_completo,
                        success=False,
                        error=str(e)
                    )
                else:
                    delay = RETRY_DELAYS[min(envio.intentos - 1, len(RETRY_DELAYS) - 1)]
                    envio.proximo_reintento = now + delay

                envio.save()
                error_count += 1

        # Summary
        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(
            self.style.SUCCESS(
                f"Reintentos completados: {success_count} éxitos, {error_count} errores"
            )
        )

    def _send_retry_notification(self, farmacia_id, numero_factura, success=True, error=None):
        """Send WebSocket notification about retry result."""
        try:
            from notifications.services import send_notification_to_farmacia

            if success:
                send_notification_to_farmacia(farmacia_id, {
                    'type': 'aeat_reintento',
                    'title': 'AEAT: Reintento exitoso',
                    'body': f'Factura {numero_factura} enviada correctamente a AEAT después de reintento.',
                    'sound': False,
                })
            else:
                send_notification_to_farmacia(farmacia_id, {
                    'type': 'aeat_error',
                    'title': 'AEAT: Error tras reintentos',
                    'body': f'Factura {numero_factura} no pudo enviarse a AEAT. Error: {error}',
                    'sound': True,
                    'invasive': True,
                })
        except Exception as e:
            logger.warning("Could not send notification: %s", e)
