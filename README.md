# Facturación electrónica B2B para farmacias

Módulo Django de facturación electrónica entre farmacias elaboradoras y dispensadoras, con cumplimiento normativo completo ante la Agencia Tributaria (AEAT).

### Adaptable a cualquier empresa

Aunque este proyecto nace en el sector farmacéutico, su arquitectura es válida para cualquier empresa española que necesite:

- **Facturación electrónica B2B** conforme a la Ley Crea y Crece, obligatoria para todas las empresas y autónomos en sus relaciones comerciales.
- **Cumplimiento VERI\*FACTU** (RD 1007/2023), aplicable a todo software de facturación en territorio español.
- **Envío telemático a la AEAT** mediante certificado digital o DNIe.
- **Cobros por adeudo directo SEPA**, utilizable por cualquier empresa que gestione cobros recurrentes a clientes (suscripciones, suministros, servicios periódicos, cuotas, etc.).
- **Generación de facturas en formato Facturae 3.2.2** con firma XAdES-EPES, el estándar exigido por las administraciones públicas y cada vez más extendido en el sector privado.

Los modelos de datos, servicios y flujos de trabajo (emisión, firma, envío, cobro, auditoría) son genéricos. Para adaptar el proyecto a otro sector basta con ajustar los modelos de producto/servicio y las plantillas, manteniendo intacta toda la lógica fiscal, de firma digital, comunicación con la AEAT y gestión de cobros SEPA.

---

## Normativa aplicable

| Norma | Descripción |
|-------|-------------|
| Ley 18/2022 (Crea y Crece) | Facturación electrónica B2B obligatoria |
| Real Decreto 1007/2023 | Sistema VERI\*FACTU antifraude |
| Facturae 3.2.2 | Formato XML oficial de factura electrónica |
| ISO 20022 pain.008 | Adeudos directos SEPA |
| XAdES-EPES | Firma electrónica avanzada |

---

## Funcionalidades

### Facturación

- Creación de facturas a partir de solicitudes de fórmulas finalizadas
- Series configurables (F, FACT, 2026...)
- Numeración automática thread-safe con bloqueo SELECT FOR UPDATE
- Múltiples tipos de IVA (superreducido 4% por defecto para medicamentos)
- Estados: **Borrador** -> **Emitida** -> **Enviada** -> **Cobrada** / **Anulada**
- Generación de PDF profesional y XML Facturae 3.2.2
- Firma digital XAdES-EPES
- Facturas rectificativas (R1-R5) y simplificadas (F2)

### VERI\*FACTU

- Cadena de hashes SHA-256 enlazados entre facturas
- Código QR con URL de verificación de la AEAT
- Registro inmutable de eventos (pista de auditoría)
- Detección de anomalías en la cadena (informativa, conforme a FAQ 15)
- CSV (Código Seguro de Verificación) de la AEAT
- Modo VERI\*FACTU desactivable con verificación local

### Envío a la AEAT

- Integración SOAP directa con los servicios web de la AEAT
- Tres entornos: simulación, pruebas (`prewww1.aeat.es`), producción (`www1.agenciatributaria.gob.es`)
- Certificados PKCS#12 (.p12/.pfx) y PKCS#11 (DNIe / tarjeta inteligente)
- Envío individual y por lotes
- Reintentos con backoff exponencial (5 min, 15 min, 60 min)
- Consulta de estado de facturas enviadas
- Tipos impositivos: IVA (01), IPSI (02), IGIC (03)

### Remesas SEPA

- Generación de XML pain.008.001.02 (adeudo directo B2B)
- Gestión de mandatos por dispensadora (esquemas CORE y B2B)
- Creación automática de remesas desde facturas emitidas
- Validación de IBAN/BIC
- Procesamiento de devoluciones bancarias (pain.002, camt.054)
- Mapeo de códigos de rechazo SEPA a descripciones en castellano

### Gestión de precios

- Precio fijo o calculado por componentes (materias primas, envase, mano de obra, margen)
- Tarifas por forma farmacéutica (cápsulas, pomadas, inyectables...)
- Factor P regional
- Precio genérico como fallback para fórmulas sin tarifa específica

### Configuración fiscal

- Razón social, NIF/CIF, domicilio fiscal
- Serie y numeración de facturas
- Cuenta bancaria IBAN/BIC para remesas
- Identificador de acreedor SEPA
- Certificado digital con contraseña cifrada
- Activación/desactivación de VERI\*FACTU
- Último hash de factura para encadenamiento

---

## Modelos de datos

### Configuración

| Modelo | Descripción |
|--------|-------------|
| `ConfiguracionFiscal` | Datos fiscales, certificado, IBAN, serie/numeración (1:1 con elaboradora) |
| `ConfiguracionPrecios` | Factor P, costes, márgenes, IVA por defecto (1:1 con elaboradora) |
| `HonorarioFormaFarmaceutica` | Honorarios por forma farmacéutica y rango de unidades |
| `PrecioFormula` | Tarifa por fórmula: precio fijo o desglosado por componentes |

### Facturación

| Modelo | Descripción |
|--------|-------------|
| `Factura` | Factura con serie, número, importes, estado, hashes VERI\*FACTU, archivos PDF/XML |
| `LineaFactura` | Líneas de factura con cantidad, precio, descuento, IVA |

### SEPA

| Modelo | Descripción |
|--------|-------------|
| `DatosBancariosDispensadora` | IBAN, BIC, mandato SEPA de cada dispensadora |
| `RemesaSEPA` | Lote de adeudos directos con referencia, fecha de cobro, estado |
| `OperacionRemesa` | Operación individual dentro de una remesa |

### AEAT

| Modelo | Descripción |
|--------|-------------|
| `EnvioAEAT` | Envío individual: tipo, estado, CSV, errores, reintentos |
| `LoteEnvioAEAT` | Lote de envíos: referencia, métricas (total, correctas, errores) |

### Auditoría

| Modelo | Descripción |
|--------|-------------|
| `RegistroEventoLedger` | Log inmutable de eventos con hash de integridad |

---

## Endpoints

### Dashboard y configuración

| Método | URL | Descripción |
|--------|-----|-------------|
| GET | `/` | Dashboard principal |
| GET/POST | `/configuracion/` | Configuración fiscal |

### Precios

| Método | URL | Descripción |
|--------|-----|-------------|
| GET | `/precios/` | Listado de tarifas |
| GET/POST | `/precios/nuevo/` | Crear tarifa |
| GET/POST | `/precios/<pk>/editar/` | Editar tarifa |
| GET/POST | `/precios/config/` | Configuración de precios |
| POST | `/precios/sincronizar-telemetria/` | Sincronizar telemetría |

### Facturas

| Método | URL | Descripción |
|--------|-----|-------------|
| GET | `/facturas/` | Listado con filtros |
| GET/POST | `/facturas/nueva/` | Crear factura |
| GET | `/facturas/<pk>/` | Detalle de factura |
| GET | `/facturas/<pk>/pdf/` | Descargar PDF |
| GET | `/facturas/<pk>/xml/` | Descargar XML Facturae |
| GET | `/facturas/<pk>/xml/firmado/` | Descargar XML firmado (XAdES-EPES) |

### Remesas SEPA

| Método | URL | Descripción |
|--------|-----|-------------|
| GET | `/remesas/` | Listado de remesas |
| GET/POST | `/remesas/nueva/` | Crear remesa |
| GET | `/remesas/<pk>/` | Detalle de remesa |
| GET | `/remesas/<pk>/xml/` | Descargar XML pain.008 |
| GET | `/remesas/<pk>/pdf/` | Descargar PDF resumen |

### AEAT / VERI\*FACTU

| Método | URL | Descripción |
|--------|-----|-------------|
| GET | `/aeat/` | Panel de control VERI\*FACTU |
| POST | `/aeat/toggle/` | Activar/desactivar VERI\*FACTU |
| POST | `/aeat/enviar/<pk>/` | Enviar factura individual |
| POST | `/aeat/enviar-lote/` | Enviar lote de facturas |
| GET | `/aeat/consultar/<pk>/` | Consultar estado en AEAT |
| GET | `/aeat/lotes/` | Listado de lotes |
| GET | `/aeat/lotes/<pk>/` | Detalle de lote |

### Devoluciones bancarias

| Método | URL | Descripción |
|--------|-----|-------------|
| GET/POST | `/bank-returns/upload/` | Subir fichero de devoluciones |
| GET | `/rechazos/` | Historial de rechazos |

### API JSON

| Método | URL | Descripción |
|--------|-----|-------------|
| POST | `/api/generar-factura/` | Generar factura desde solicitudes |
| POST | `/api/generar-remesa/` | Generar remesa SEPA |
| GET | `/api/solicitudes-pendientes/` | Solicitudes pendientes de facturar |
| POST | `/api/factura/<pk>/estado/` | Cambiar estado de factura |
| POST | `/api/aeat/enviar/` | Enviar facturas a AEAT (batch) |
| GET | `/api/aeat/estado/` | Estado de envíos AEAT |

---

## Servicios

| Servicio | Archivo | Responsabilidad |
|----------|---------|-----------------|
| `FacturacionService` | `services/facturacion.py` | Creación, emisión y anulación de facturas; cálculo de importes |
| `VerifactuService` | `services/verifactu.py` | Hashes SHA-256 encadenados, QR, registro inmutable de eventos |
| `AEATService` | `services/aeat.py` | Comunicación SOAP con AEAT; envío, consulta, gestión de certificados |
| `SepaService` | `services/sepa.py` | Generación de XML pain.008, validación de mandatos, creación de remesas |
| `FacturaeService` | `services/facturae.py` | Generación de XML Facturae 3.2.2, firma XAdES-EPES |
| `PdfService` | `services/pdf.py` | Generación de PDFs de facturas y remesas con ReportLab |
| `BankReturnService` | `services/bank_return.py` | Parseo de devoluciones pain.002 / camt.054, mapeo de códigos de rechazo |

---

## Comandos de gestión

### `enviar_aeat`

Envía facturas a la AEAT por línea de comandos.

```bash
python manage.py enviar_aeat [opciones]
```

| Opción | Descripción |
|--------|-------------|
| `--factura <id>` | Enviar una factura concreta |
| `--elaboradora <id>` | Filtrar por elaboradora |
| `--dry-run` | Validar sin enviar |
| `--force` | Reenviar facturas ya enviadas |
| `--testing` | Entorno de pruebas |
| `--production` | Entorno de producción |
| `--simulation` | Modo simulación (por defecto en DEBUG) |
| `--pin <pin>` | PIN para PKCS#11 (tarjeta inteligente) |
| `--retry-pending` | Reintentar envíos fallidos con backoff exponencial |

### `generar_facturas_mensuales`

Genera facturas mensuales automáticamente a partir de solicitudes pendientes.

```bash
python manage.py generar_facturas_mensuales [opciones]
```

| Opción | Descripción |
|--------|-------------|
| `--year <año>` `--month <mes>` | Periodo de facturación (por defecto: mes anterior) |
| `--elaboradora <id>` | Filtrar por elaboradora |
| `--dry-run` | Mostrar qué se generaría sin crear nada |
| `--emit` | También emitir las facturas generadas |

Ejemplo de cron para ejecución mensual:

```cron
0 2 1 * * python manage.py generar_facturas_mensuales
```

---

## Dependencias Python

| Paquete | Uso |
|---------|-----|
| Django | Framework web |
| zeep | Cliente SOAP para AEAT |
| lxml | Generación y parseo de XML |
| ReportLab | Generación de PDFs |
| signxml | Firmas digitales XAdES |
| cryptography | Manejo de certificados PKCS#12 |
| qrcode | Generación de códigos QR |
| python-pkcs11 | Soporte para tarjetas inteligentes |
| requests | Cliente HTTP |

---

## Seguridad

- Decorador `@ledger_required` en todas las vistas (login + asignación de elaboradora)
- Sin bypass para staff/superusuario: se requiere asignación explícita
- Protección CSRF en todos los formularios
- Prevención de inyección SQL vía Django ORM
- Contraseñas de certificados cifradas con Django Signer
- Validación de tipo y tamaño en subida de archivos
- Log de intentos de acceso no autorizado
- Modelos de auditoría en solo lectura en admin (sin permisos de añadir/editar/borrar)
- Registro inmutable de eventos con hash de integridad

---

## Estructura del proyecto

```
ledger/
├── admin.py                  # Configuración del admin de Django
├── apps.py                   # AppConfig
├── forms.py                  # Formularios de validación
├── models.py                 # Modelos de datos
├── urls.py                   # Rutas URL
├── views.py                  # Vistas y endpoints API
├── __init__.py
├── management/
│   └── commands/
│       ├── enviar_aeat.py
│       └── generar_facturas_mensuales.py
├── migrations/
│   ├── 0001_initial.py
│   ├── 0002_add_csv_aeat_to_factura.py
│   ├── 0003_add_pkcs11_support.py
│   ├── 0004_aeat_submission_models.py
│   ├── 0005_add_verifactu_habilitado.py
│   ├── 0006_precios_formulas_redesign.py
│   ├── 0007_alter_configuracionfiscal_tipo_iva_default.py
│   └── 0008_add_subsanacion_and_rechazo_previo_fields.py
├── services/
│   ├── aeat.py               # Comunicación SOAP con AEAT
│   ├── bank_return.py         # Procesamiento de devoluciones bancarias
│   ├── facturacion.py         # Lógica de facturación
│   ├── facturae.py            # Generación de XML Facturae 3.2.2
│   ├── pdf.py                 # Generación de PDFs
│   ├── sepa.py                # Generación de XML SEPA pain.008
│   ├── verifactu.py           # Cumplimiento VERI*FACTU
│   └── schemas/
│       ├── Facturaev3_2_2.xsd
│       └── xmldsig-core-schema.xsd
└── templates/ledger/
    ├── dashboard.html
    ├── configuracion_fiscal.html
    ├── facturas_list.html
    ├── factura_create.html
    ├── factura_detail.html
    ├── precios_list.html
    ├── precio_form.html
    ├── precios_config.html
    ├── remesas_list.html
    ├── remesa_create.html
    ├── remesa_detail.html
    ├── aeat_panel.html
    ├── aeat_toggle_verifactu.html
    ├── aeat_lotes_list.html
    ├── aeat_lote_detail.html
    ├── bank_return_upload.html
    └── rejection_history.html
```

---

## Licencia

Este proyecto es software libre. Puedes usarlo, modificarlo y distribuirlo libremente.
