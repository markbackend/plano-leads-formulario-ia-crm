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

## Revisión (27-11-2026, revisor que no lo construyó)

**Instalación limpia** (clon del repo en `salidas/revision`, sin `.venv`), siguiendo el README al pie de la letra:
`python -m venv`, `pip install -r requirements.txt`, `pytest` (142/142) y `demo.py` (DEMO OK). Servidor real
con el comando del README (puerto 8792, sin `.env`): `/salud`, `/formulario`, `/docs` 200; `/admin/leads` 503 sin
`ADMIN_CLAVE`; webhook sin firma 401; verificación de Meta con token malo 403; formulario sin consentimiento 422.
Ahí apareció el primer bug: el formulario aceptó `15 5897-3378` y le "escribió" a 5491558973378.

**Bugs encontrados** (cada uno con una prueba en `tests/test_revision_3.py` escrita ANTES del arreglo; las 14
pruebas nuevas fallaban con el código anterior):
1. Celular sin código de área (`15 5897-3378`) se guardaba como un número inventado → ahora se rechaza y se pide
   con código de área (`normalizar.py`).
2. "baja" en cualquier frase ("la temperatura no baja", "planta baja") daba de baja al lead → solo "baja"/"stop"
   solos o pedidos explícitos ("dame de baja", "no me escriban más") (`flujo.py`).
3. Meta Lead Ads: aviso con varios leads donde uno no se podía leer → 503, pero los anteriores quedaban marcados
   y sus tareas no corrían (FastAPI no corre tareas si hay error): se perdían en el reintento → se olvidan todos
   los del aviso (`app.py`).
4. "Reanudar bot" en un lead derivado no hacía nada (seguía `derivado`) → vuelve a `calificando` (`app.py`).
5. Si fallaba el aviso al vendedor de un lead que pidió una persona, nunca se reintentaba → la tarea también
   toma los `derivado` sin aviso (`almacen.py`).
6. Pipedrive: si la nota fallaba después de crear persona y lead, el reintento creaba otro lead → lo ya creado
   viaja en el error y se guarda (`crm.py`, `flujo.py`).
7. Con la IA caída, "quiero hablar con una persona" no derivaba → regla del backend además de la IA (`flujo.py`).
8. Formulario JSON con teléfono numérico o `consentimiento: "si"` daba 422 y el lead se perdía (`fuentes.py`).
9. Formulario sin `id`: el id del evento era el hash del cuerpo, así que la misma persona que volvía a llenarlo
   igual días después se descartaba para siempre → el id incluye la firma con hora (`app.py`).
10. `Procfile` con `--proxy-headers` pero sin `--forwarded-allow-ips`: en un PaaS todos los envíos parecían de la
    misma IP y el tope por IP (10/h) frenaba a todos los clientes.

**Documentación oficial** (releída hoy): confirmado lo central de Typeform, Meta Lead Ads, Graph v27.0, WhatsApp,
HubSpot, Pipedrive, Sheets y Uvicorn. Corregido en el README: permisos de Meta (falta `pages_manage_ads` para leer
leads), regla de desactivación de Typeform, rutas con fecha de HubSpot; se sacó la mención a `revisar_entrega.py`
(no está en este repo). Detalle en `APRENDIZAJE.md` §9.

**Pruebas:** antes 142 pasan; después 165 pasan, 0 fallan (23 nuevas contando los casos parametrizados). Demo OK.

**Sigue sin probar:** ninguna API con cuenta real; valores internos de `hs_lead_status`; despliegue detrás de un
proxy real. Aviso de terceros en pytest (Starlette recomienda `httpx2` para el TestClient), no afecta.
