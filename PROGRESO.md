# PROGRESO - plano-leads-formulario-ia-crm

- [x] Paso 0: carpeta vacía, se arranca de cero (27-11-2026).
- [x] Paso 1a: leída la guía (INDICE, temas 15 y 17, partes de 05/16) y el plano de turnos (whatsapp.py, config, app, conftest) y la IA del plano chatbot.
- [x] Paso 1b: investigar documentación oficial (Typeform, Meta Lead Ads, HubSpot, Pipedrive, Sheets, WhatsApp) -> APRENDIZAJE.md
- [x] Paso 2: construir (leads/: config, normalizar, negocio, extraccion, ia, whatsapp, firmas, fuentes, crm, almacen, flujo, servicios, app). Humo manual OK.
- [x] Paso 3: pruebas + demo (129 pasan: test_datos, test_flujo, test_seguimientos, test_integraciones, test_app; demo.py < 1 s). Bug hallado: apóstrofo en teléfonos "+549" en Sheets (arreglado). .env.example, .gitignore, LICENSE, Procfile listos.
- [x] Paso 4: segunda vuelta. Instalación limpia en salidas/instalacion-limpia: 142 pasan + demo OK (borrada después).
  Servidor real uvicorn :8791: 10 pedidos OK (salud, formulario firmado 202 / firma mala 401, verificación Meta,
  charla demo, formulario público, API con/sin clave, tablero, docs) y apagado. revisar_entrega.py: sin problemas
  (marcó claves de mentira en demo.py: movidas a un dict). 6 bugs arreglados con prueba en tests/test_revision.py.
- [x] Paso 5: documentar (README, PLANO.json, ESTADO.json, LICENSE, .gitignore)
- [x] Paso 6: git init, identidad local markbackend, commit ca86904, remote origin agregado. Sin push.
