"""
URL configuration for the Ledger (B2B Invoicing) module.

All URLs are protected by:
1. Login requirement
2. SiteConfiguration.enable_ledger check
3. Elaboradora role verification
"""
from django.urls import path

from . import views

app_name = 'ledger'

urlpatterns = [
    # Dashboard
    path('', views.dashboard, name='dashboard'),

    # Configuracion Fiscal
    path('configuracion/', views.configuracion_fiscal, name='configuracion_fiscal'),

    # Precios
    path('precios/', views.precios_list, name='precios_list'),
    path('precios/nuevo/', views.precio_create, name='precio_create'),
    path('precios/<int:pk>/', views.precio_detail, name='precio_detail'),
    path('precios/<int:pk>/editar/', views.precio_edit, name='precio_edit'),
    path('precios/config/', views.precios_config, name='precios_config'),
    path('precios/sincronizar-telemetria/', views.sincronizar_telemetria, name='sincronizar_telemetria'),

    # Compatibility redirects
    path('tarifas/', views.precios_list, name='tarifas_list'),

    # Facturas
    path('facturas/', views.facturas_list, name='facturas_list'),
    path('facturas/nueva/', views.factura_create, name='factura_create'),
    path('facturas/<int:pk>/', views.factura_detail, name='factura_detail'),
    path('facturas/<int:pk>/pdf/', views.factura_pdf, name='factura_pdf'),
    path('facturas/<int:pk>/xml/', views.factura_xml, name='factura_xml'),
    path('facturas/<int:pk>/xml/firmado/', views.factura_xml_firmado, name='factura_xml_firmado'),

    # Remesas SEPA
    path('remesas/', views.remesas_list, name='remesas_list'),
    path('remesas/nueva/', views.remesa_create, name='remesa_create'),
    path('remesas/<int:pk>/', views.remesa_detail, name='remesa_detail'),
    path('remesas/<int:pk>/xml/', views.remesa_xml, name='remesa_xml'),
    path('remesas/<int:pk>/pdf/', views.remesa_pdf, name='remesa_pdf'),

    # Bank Returns
    path('bank-returns/upload/', views.bank_return_upload, name='bank_return_upload'),
    path('rechazos/', views.rejection_history, name='rejection_history'),

    # AEAT VERI*FACTU
    path('aeat/', views.aeat_panel, name='aeat_panel'),
    path('aeat/toggle/', views.aeat_toggle_verifactu, name='aeat_toggle_verifactu'),
    path('aeat/enviar/<int:pk>/', views.aeat_enviar_factura, name='aeat_enviar_factura'),
    path('aeat/enviar-lote/', views.aeat_enviar_lote, name='aeat_enviar_lote'),
    path('aeat/consultar/<int:pk>/', views.aeat_consultar_factura, name='aeat_consultar_factura'),
    path('aeat/lotes/', views.aeat_lotes_list, name='aeat_lotes_list'),
    path('aeat/lotes/<int:pk>/', views.aeat_lote_detail, name='aeat_lote_detail'),

    # API endpoints
    path('api/generar-factura/', views.api_generar_factura, name='api_generar_factura'),
    path('api/generar-remesa/', views.api_generar_remesa, name='api_generar_remesa'),
    path('api/solicitudes-pendientes/', views.api_solicitudes_pendientes, name='api_solicitudes_pendientes'),
    path('api/factura/<int:pk>/estado/', views.api_factura_cambiar_estado, name='api_factura_cambiar_estado'),
    path('api/aeat/enviar/', views.api_aeat_enviar, name='api_aeat_enviar'),
    path('api/aeat/estado/', views.api_aeat_estado, name='api_aeat_estado'),
]
