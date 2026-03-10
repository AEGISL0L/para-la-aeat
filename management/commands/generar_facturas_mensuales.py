"""
Management command to generate monthly invoices automatically.

This command generates invoices for all pending (finalized) solicitudes
for each elaboradora-dispensadora pair within a billing period.

Usage:
    # Generate invoices for previous month
    python manage.py generar_facturas_mensuales

    # Generate for specific month
    python manage.py generar_facturas_mensuales --year 2026 --month 1

    # Dry run (show what would be generated)
    python manage.py generar_facturas_mensuales --dry-run

    # For specific elaboradora
    python manage.py generar_facturas_mensuales --elaboradora 4

Typically run via cron on the 1st of each month:
    0 2 1 * * cd /path/to/project && python manage.py generar_facturas_mensuales
"""
import logging
from datetime import date
from dateutil.relativedelta import relativedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Generate monthly invoices for pending solicitudes'

    def add_arguments(self, parser):
        parser.add_argument(
            '--year',
            type=int,
            help='Year to generate invoices for (default: previous month)',
        )
        parser.add_argument(
            '--month',
            type=int,
            help='Month to generate invoices for (1-12)',
        )
        parser.add_argument(
            '--elaboradora',
            type=int,
            help='Only generate for specific elaboradora ID',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Show what would be generated without creating invoices',
        )
        parser.add_argument(
            '--emit',
            action='store_true',
            help='Also emit invoices (change from borrador to emitida)',
        )

    def handle(self, *args, **options):
        from solicitudes.models import FarmaciaElaboradora, FarmaciaDispensadora, SiteConfiguration
        from ledger.models import ConfiguracionFiscal
        from ledger.services.facturacion import FacturacionService

        # Check if ledger is enabled
        config = SiteConfiguration.get_config()
        if not config.enable_ledger:
            raise CommandError('El modulo ledger no esta habilitado')

        # Determine billing period
        if options['year'] and options['month']:
            periodo_inicio = date(options['year'], options['month'], 1)
        else:
            # Default: previous month
            today = date.today()
            periodo_inicio = (today.replace(day=1) - relativedelta(months=1))

        periodo_fin = (periodo_inicio + relativedelta(months=1)) - relativedelta(days=1)

        self.stdout.write(
            f"Generando facturas para periodo: {periodo_inicio} - {periodo_fin}"
        )

        # Get elaboradoras to process
        elaboradoras = FarmaciaElaboradora.objects.all()
        if options['elaboradora']:
            elaboradoras = elaboradoras.filter(pk=options['elaboradora'])

        total_facturas = 0
        total_lineas = 0
        total_importe = 0

        for elaboradora in elaboradoras:
            # Check if elaboradora has fiscal config
            if not ConfiguracionFiscal.objects.filter(
                farmacia=elaboradora,
                activo=True
            ).exists():
                self.stdout.write(
                    self.style.WARNING(
                        f"  Saltando {elaboradora.nombre}: sin configuracion fiscal"
                    )
                )
                continue

            self.stdout.write(f"\nElaboradora: {elaboradora.nombre}")

            service = FacturacionService(elaboradora)

            # Get pending solicitudes grouped by dispensadora
            solicitudes = service.get_solicitudes_pendientes_facturar(
                desde=periodo_inicio,
                hasta=periodo_fin
            )

            if not solicitudes.exists():
                self.stdout.write(
                    self.style.NOTICE("  No hay solicitudes pendientes")
                )
                continue

            # Group by dispensadora
            dispensadoras_map = {}
            for sol in solicitudes:
                disp = sol.farmacia_dispensadora
                if disp not in dispensadoras_map:
                    dispensadoras_map[disp] = []
                dispensadoras_map[disp].append(sol)

            for dispensadora, sols in dispensadoras_map.items():
                self.stdout.write(
                    f"  Dispensadora: {dispensadora.nombre} ({len(sols)} solicitudes)"
                )

                if options['dry_run']:
                    # Calculate what would be generated
                    importe_estimado = 0
                    for sol in sols:
                        tarifa = service.get_tarifa_for_solicitud(sol)
                        if tarifa:
                            _, _, _, total = service.calcular_importe_linea(sol, tarifa)
                            importe_estimado += total
                    self.stdout.write(
                        self.style.SUCCESS(
                            f"    [DRY RUN] Importe estimado: {importe_estimado:.2f} EUR"
                        )
                    )
                    total_lineas += len(sols)
                    total_importe += float(importe_estimado)
                    total_facturas += 1
                else:
                    # Actually create invoice
                    try:
                        with transaction.atomic():
                            factura = service.crear_factura(
                                dispensadora=dispensadora,
                                solicitudes=list(sols),
                                periodo_inicio=periodo_inicio,
                                periodo_fin=periodo_fin,
                            )

                            self.stdout.write(
                                self.style.SUCCESS(
                                    f"    Factura creada: {factura.numero_completo} "
                                    f"({factura.lineas.count()} lineas, "
                                    f"{factura.total_factura:.2f} EUR)"
                                )
                            )

                            # Optionally emit
                            if options['emit']:
                                service.emitir_factura(factura)
                                self.stdout.write(
                                    self.style.SUCCESS(f"    Factura emitida")
                                )

                            total_facturas += 1
                            total_lineas += factura.lineas.count()
                            total_importe += float(factura.total_factura)

                    except Exception as e:
                        self.stdout.write(
                            self.style.ERROR(f"    Error: {e}")
                        )
                        logger.exception(
                            "Error creating invoice for %s -> %s",
                            elaboradora.nombre,
                            dispensadora.nombre
                        )

        # Summary
        self.stdout.write("\n" + "=" * 60)
        prefix = "[DRY RUN] " if options['dry_run'] else ""
        self.stdout.write(
            self.style.SUCCESS(
                f"{prefix}Resumen: {total_facturas} facturas, "
                f"{total_lineas} lineas, {total_importe:.2f} EUR"
            )
        )
