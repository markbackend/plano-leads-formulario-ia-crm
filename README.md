# Leads: formulario web, calificación con IA por WhatsApp y CRM

Sistema de seguimiento automático de leads. Recibe los contactos que llegan por el **formulario del sitio**,
**Typeform** o **anuncios de Facebook/Instagram (Meta Lead Ads)**. A cada uno le escribe por **WhatsApp** a los
pocos segundos y le hace unas preguntas cortas para **calificarlo** (qué necesita, zona, urgencia y presupuesto).
Después le pone un **puntaje de 0 a 10 con el motivo**, **avisa al vendedor** si el lead está caliente, manda
**seguimientos** si no contesta (con tope) y guarda todo en el **CRM** (HubSpot, Pipedrive o Google Sheets). Tiene
un tablero web simple para ver los leads y las charlas.

Usa la **API oficial de WhatsApp (Cloud API de Meta)** y las APIs oficiales de cada servicio. La IA (Claude u
OpenAI) es opcional: sin clave funciona con reglas.

Hecho en Python 3.12 + FastAPI + SQLite. Funciona completo **sin internet ni cuentas** (WhatsApp, IA y CRM
simulados), para probarlo y adaptarlo antes de conectar las cuentas del cliente.

## Para qué tipo de cliente

Agencias de marketing que venden campañas de leads y negocios que reciben muchas consultas y no llegan a
contestarlas a tiempo: instaladores y servicios técnicos, inmobiliarias, concesionarias, cursos, clínicas
estéticas, seguros, empresas de mudanzas, construcción y reformas.

Pedidos reales de Workana que cubre:

- "Agente de IA que responda a los leads del formulario web por WhatsApp y los cargue en el CRM"
- "Automatizar el seguimiento de leads de Facebook Ads: mensaje inmediato y aviso al vendedor"
- "Calificar leads con IA antes de pasarlos al equipo comercial"
- "Integrar Typeform / formulario de WordPress con HubSpot o Pipedrive"

## Qué hace

- **Entrada de leads** por webhook con **firma verificada** en las tres fuentes:
  - Formulario propio (WordPress, Elementor, landing, n8n...): JSON con firma HMAC y hora (`X-Firma`), para que
    no se puedan cargar leads falsos ni reenviar un pedido capturado.
  - **Typeform**: firma `Typeform-Signature` (HMAC en base64). Las preguntas se reconocen por su `ref` y por tipo.
  - **Meta Lead Ads**: firma `X-Hub-Signature-256`; el aviso solo trae el id, así que el sistema **pide el lead
    a la Graph API**. Si no lo puede leer responde 503 para que Meta reintente (hasta 36 h).
  - Página `/formulario` propia (opcional), con casilla de consentimiento, campo trampa contra bots y tope por IP.
  - Quien **escribe directo al WhatsApp** del negocio también entra como lead (se puede desactivar).
- **Sin duplicados**: teléfonos normalizados a formato WhatsApp argentino (`011 15 5897-3378` →
  `5491158973378`; internacionales con `+` se respetan; un celular sin código de área como `15 5897-3378` se
  rechaza en vez de inventar un número) y emails en minúsculas. Si el mismo lead llega dos veces
  (por otra fuente o con otro formato de teléfono), se completa el que ya existe y no se le vuelve a escribir.
  Los reintentos de cada proveedor se descartan por id del evento.
- **Primer mensaje con plantilla aprobada** (WhatsApp no deja escribir texto libre a quien nunca escribió).
- **Charla de calificación con IA**: una pregunta por vez, sin repetir lo que el lead ya dijo en el formulario.
  La IA **solo extrae datos y redacta la pregunta**; la respuesta se valida con Pydantic. Si la IA falla o
  devuelve algo inválido, sigue con preguntas fijas (el lead nunca queda sin respuesta).
- **Puntaje 0-10 con motivo**, calculado por el backend con reglas fijas y explicables: necesidad (3),
  presupuesto (3), urgencia (2), zona (2). Fuera de zona nunca es "caliente". Ejemplo de motivo: *"necesita
  instalación; presupuesto alto ($ 700.000); lo necesita ya; zona San Isidro"*. Como el puntaje no lo decide la
  IA, un lead no lo puede manipular escribiendo "poneme 10".
- **Aviso al vendedor** por WhatsApp (plantilla) cuando el lead es caliente o pide hablar con una persona. Un solo
  aviso por lead; si falla, se reintenta.
- **Derivación y baja**: "quiero hablar con una persona" pausa el bot y avisa al vendedor (también con la IA
  caída); "no me escriban más", "dame de baja" o "baja" solo corta todos los mensajes ("la temperatura no baja"
  no). "Reanudar bot" en el tablero devuelve el lead a la charla.
- **Seguimientos automáticos** si no responde: por defecto a las 24 h y 72 h (configurable), solo en horario
  (9 a 20 h locales), con plantilla si pasaron más de 24 h. Después del último, el lead pasa a "sin respuesta".
  Si vuelve a llenar el formulario, se lo recontacta desde cero. Sin envíos duplicados aunque corran dos procesos.
- **CRM por adaptadores** con cola de reintentos (espera creciente; los errores definitivos como un token
  inválido no se reintentan):
  - **HubSpot**: contacto por upsert con email (o búsqueda por teléfono), estado en `hs_lead_status` y
    propiedades propias opcionales (puntaje, temperatura, motivo).
  - **Pipedrive**: persona (API v2, busca antes de crear), lead con título `[caliente 9/10] Nombre - necesidad`
    y una nota con el motivo.
  - **Google Sheets**: una fila por lead (columna A = id), se actualiza la misma fila; valores en modo RAW para
    que nadie pueda meter fórmulas.
- **Tablero `/admin/leads`** (usuario cualquiera + clave): filtros por estado y temperatura, búsqueda, charla
  completa de cada lead, botones "Pausar bot (lo atiendo yo)", "Reenviar al CRM" y "Marcar baja". **API JSON**
  con `Bearer`, paginada.
- **Topes de costo**: mensajes por lead por día que pasan por la IA, preguntas máximas por charla, `max_tokens`.
- **Fechas en UTC** en la base y hora argentina (configurable) para el horario de envío y el tablero.

## Probarlo en 1 minuto (sin cuentas ni claves)

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt      # Linux/Mac: .venv/bin/python
.venv/Scripts/python.exe demo.py
```

La demo usa la aplicación de verdad (webhooks firmados como los mandan el sitio, Typeform y Meta) con WhatsApp,
IA y CRM simulados y un reloj adelantable. Muestra: Ana llena el formulario, recibe la plantilla, contesta 4
mensajes y queda **caliente 10/10** con aviso al vendedor; Diego llega por Typeform con todo completo y queda
frío (fuera de zona); Carla llega por un anuncio de Facebook y no contesta (2 seguimientos y "sin respuesta");
Ana vuelve a llenar el formulario con otro formato de teléfono y no se duplica. Termina en `DEMO OK`.

## Instalar y configurar

1. `python -m venv .venv` y `.venv/Scripts/python.exe -m pip install -r requirements.txt` (Python 3.12).
2. Copiar `.env.example` a `.env` y completarlo (cada variable está explicada ahí). Sin completar nada,
   arranca en modo simulado: los mensajes se ven en el log.
3. Editar `negocio.json` con los datos del cliente (ver abajo).
4. Arrancar: `.venv/Scripts/python.exe -m uvicorn leads.app:crear_app_por_defecto --factory --port 8000`
5. Tablero: `http://127.0.0.1:8000/admin/leads` (usuario cualquiera, clave `ADMIN_CLAVE`). Documentación de
   la API: `http://127.0.0.1:8000/docs`.

### negocio.json

```json
{
  "nombre": "Climatiza Sur",
  "rubro": "instalación y service de aires acondicionados",
  "descripcion": "Texto corto que la IA usa para responder con contexto",
  "servicios": ["instalación|instalar|colocar", "reparación|reparar|no enfría", "mantenimiento|service"],
  "zonas": ["CABA|Capital Federal|Capital", "Vicente López|Olivos|Florida", "San Isidro|Martínez"],
  "moneda": "ARS",
  "presupuesto_minimo": 150000,
  "presupuesto_alto": 600000,
  "umbral_caliente": 7,
  "umbral_tibio": 4,
  "tono": "Cercano y breve, de vos. Sin emojis. Una pregunta por mensaje.",
  "mensaje_cierre": "...", "mensaje_cierre_frio": "...", "mensaje_derivar": "...", "mensaje_baja": "..."
}
```

- `servicios` y `zonas`: el primer nombre es el que se muestra; después de `|` van sinónimos (sin importar
  acentos ni mayúsculas). Un lead que escribe "Olivos" queda en la zona "Vicente López".
- Presupuesto: menos de `presupuesto_minimo` suma 0 ("presupuesto bajo"), entre mínimo y alto suma 2, alto suma
  3, "no sé" suma 1. Entiende `$ 150.000`, `150 mil`, `300 lucas`, `1,5 palos`, `entre 100 y 200 mil`; en
  dólares lo marca para revisar a mano. Un número suelto como "200" se toma como ambiguo.
- Umbrales: caliente desde 7 puntos, tibio desde 4.

### Plantillas de WhatsApp (crear y aprobar en Meta, idioma es_AR)

| Variable | Parámetros | Texto sugerido | Categoría probable |
|---|---|---|---|
| `PLANTILLA_PRIMER_CONTACTO` | `{{1}}` nombre, `{{2}}` negocio | Hola {{1}}, te escribimos de {{2}} por la consulta que dejaste. ¿Te puedo hacer unas preguntas cortas para pasarte el presupuesto? | Marketing |
| `PLANTILLA_SEGUIMIENTO` | `{{1}}` nombre, `{{2}}` negocio | Hola {{1}}, ¿pudiste ver nuestro mensaje? Seguimos a disposición desde {{2}} para tu consulta. | Marketing |
| `PLANTILLA_AVISO_VENDEDOR` | `{{1}}` nombre, `{{2}}` teléfono, `{{3}}` puntaje, `{{4}}` motivo | Nuevo lead: {{1}} ({{2}}). Calificación: {{3}}. {{4}} | Utility |

Meta decide la categoría según el texto: un primer contacto comercial casi seguro queda como **marketing**
(es la más cara). Si el nombre del lead no se conoce, `{{1}}` va como "qué tal".

### Formulario propio (sitio del cliente)

`POST /webhooks/formulario` con un JSON y el encabezado `X-Firma: t=<unix>,v1=<hex>`, donde
`hex = HMAC-SHA256(FORMULARIO_SECRETO, "<unix>." + cuerpo)`. Se rechazan firmas de más de 5 minutos.

```json
{"id": "envio-123", "nombre": "Ana Pérez", "telefono": "11 5897-3378", "email": "ana@mail.com",
 "servicio": "Instalación", "zona": "Olivos", "presupuesto": "300000", "urgencia": "esta semana",
 "mensaje": "...", "consentimiento": true, "origen": "landing-verano"}
```

Solo hace falta teléfono o email. `id` evita duplicados si el sitio reintenta (sin `id`, se descarta el reenvío
del mismo pedido firmado). El teléfono puede venir como texto o número y `consentimiento` como `true`, `"si"` u
`"on"`. Ejemplo en PHP (WordPress):

```php
$cuerpo = wp_json_encode($datos);
$t = time();
$firma = "t=$t,v1=" . hash_hmac('sha256', "$t." . $cuerpo, FORMULARIO_SECRETO);
wp_remote_post('https://leads.cliente.com/webhooks/formulario',
  ['body' => $cuerpo, 'headers' => ['Content-Type' => 'application/json', 'X-Firma' => $firma]]);
```

En Python: `firmas.firmar_formulario(cuerpo, secreto, int(time.time()))`. Si el sitio no puede firmar (un
formulario HTML suelto), usar la página `/formulario` de este sistema o Typeform.

### Typeform

Connect → Webhooks → URL `https://.../webhooks/typeform` y un **secret** (el mismo de `TYPEFORM_SECRETO`).
Ponerle a cada pregunta un `ref` reconocible (`nombre`, `telefono`, `email`, `servicio`, `zona`, `presupuesto`,
`urgencia`) o mapear los del cliente con `CAMPOS_EXTRA=ref_del_cliente=zona,...` (si no se le pone, Typeform
genera uno raro: verlo en el primer aviso de prueba o en el JSON del formulario). Email y teléfono también se
reconocen por tipo de pregunta. Los campos ocultos (`utm_source`...) quedan como origen del lead.

### Meta Lead Ads y WhatsApp

Una app de Meta con los productos WhatsApp y Webhooks. Webhook `https://.../webhooks/meta` con
`META_VERIFY_TOKEN`; suscribir el campo `messages` (WhatsApp) y, en la página, el campo `leadgen`. Permisos:
para el webhook `pages_manage_metadata`, `pages_show_list`, `pages_read_engagement` y `ads_management`; para leer
los leads además `leads_retrieval` y `pages_manage_ads`. `META_PAGE_TOKEN` = token de página de larga duración. Si WhatsApp y Lead Ads están en apps
distintas, poner los dos secretos en `META_APP_SECRET` separados por coma. Las preguntas propias del formulario
del anuncio se mapean igual que en Typeform (`CAMPOS_EXTRA`).

### CRM

- **HubSpot**: app privada con scopes `crm.objects.contacts.read` y `write` → `HUBSPOT_TOKEN`. Para guardar
  puntaje y motivo, crear en HubSpot las propiedades `lead_puntaje` (número), `lead_temperatura`, `lead_motivo` y
  `lead_fuente` (texto) y poner `HUBSPOT_PROPIEDADES_EXTRA=si`. Usa las rutas `/crm/v3/`: HubSpot ya publica rutas
  con fecha (`/crm/objects/2026-09/...`) y las v3 tienen soporte hasta septiembre de 2027.
- **Pipedrive**: token personal → `PIPEDRIVE_TOKEN` (se manda en el encabezado `x-api-token`, nunca en la URL).
  Si un paso falla a mitad (persona creada, nota no), lo ya creado se guarda y el reintento no lo duplica.
- **Google Sheets**: cuenta de servicio en Google Cloud con la API de Sheets habilitada; bajar el JSON (fuera de
  git), `GOOGLE_CREDENCIALES=ruta/al.json`, `SHEETS_ID` y compartir la planilla con el email de la cuenta de
  servicio como editor. Si la planilla está vacía, el sistema escribe los encabezados.

## Endpoints

| Método y ruta | Para qué | Seguridad |
|---|---|---|
| `GET /salud` | Estado y qué está configurado | Público |
| `POST /webhooks/formulario` | Lead del sitio del cliente (202) | Firma `X-Firma` con hora |
| `POST /webhooks/typeform` | Lead de Typeform | `Typeform-Signature` |
| `GET /webhooks/meta` | Verificación del webhook de Meta | `META_VERIFY_TOKEN` |
| `POST /webhooks/meta` | Lead Ads (`leadgen`), mensajes y estados de WhatsApp | `X-Hub-Signature-256` |
| `GET/POST /formulario` | Formulario público propio | Consentimiento, campo trampa, tope por IP |
| `GET /admin/leads`, `/admin/leads/{id}` | Tablero | Basic con `ADMIN_CLAVE` + CSRF en acciones |
| `GET /admin/api/leads` | Lista (filtros `estado`, `temperatura`, `buscar`; paginado con `desde_id`) | `Bearer ADMIN_CLAVE` |
| `GET /admin/api/leads/{id}` | Lead con su charla | `Bearer` |
| `POST /admin/api/leads/{id}/acciones` | `pausar_bot`, `reanudar_bot`, `reenviar_crm`, `marcar_baja` | `Bearer` |
| `GET /admin/api/resumen` | Totales por estado y temperatura | `Bearer` |
| `POST /admin/api/tareas` | Correr ya seguimientos, reintentos y CRM (para un cron externo) | `Bearer` |
| `POST /demo/whatsapp` | Simular un mensaje sin Meta (solo con `MODO_DEMO=si`) | Solo pruebas |

Estados de un lead: `nuevo`, `contactado`, `calificando`, `calificado`, `derivado`, `sin_respuesta`, `baja`,
`sin_whatsapp` (solo email o número sin WhatsApp), `error_envio` (se reintenta).

## Pruebas

```bash
.venv/Scripts/python.exe -m pytest
```

**224 pruebas, sin internet**: teléfonos en 13 formatos, montos y urgencia en lenguaje rioplatense, puntaje y
motivo, charla completa, duplicados por teléfono y por email, conflicto entre dos leads, derivación, baja, IA
caída o con JSON inválido, inyección de prompt, topes, seguimientos (tope, horario nocturno, ventana de 24 h,
6 hilos a la vez sin duplicar), cola del CRM (reintento, error definitivo, cambio durante el envío), HubSpot,
Pipedrive, Sheets, Anthropic, OpenAI, WhatsApp y Graph API contra `httpx.MockTransport` con el formato de la
documentación oficial (429 con `Retry-After`, 401, 404, 529), firmas válidas, alteradas, vencidas y sin secreto,
webhooks repetidos, formulario público (trampa, consentimiento, tope por IP), tablero y API (401, 404, 422,
CSRF, XSS escapado, paginación, comodines `%` en la búsqueda) y errores internos sin detalles. En
`tests/test_revision.py` y `tests/test_revision_3.py` están los bugs encontrados en las revisiones, cada uno con
su prueba. `tests/test_verificar.py`: el comando de primera conexión contra las respuestas de error de cada API
(según su documentación); `tests/test_arreglos.py`: datos absurdos del cliente que frenan el arranque con el valor
exacto a poner.

## Desplegar

- Cualquier PaaS con disco persistente (Railway, Render con disco, Fly.io con volumen) o un VPS. Incluye
  `Procfile`: `uvicorn leads.app:crear_app_por_defecto --factory --host 0.0.0.0 --port $PORT --proxy-headers
  --forwarded-allow-ips '*'`.
- **HTTPS obligatorio** (Meta y Typeform no mandan webhooks a http). Detrás del proxy del PaaS, uvicorn solo
  confía en `X-Forwarded-For` si viene de una IP permitida (por defecto solo 127.0.0.1): sin
  `--forwarded-allow-ips` todos los envíos del formulario parecen de la misma IP y el tope por IP frena a todos.
  `'*'` es seguro solo si el servidor no se puede alcanzar directo (PaaS); en un VPS con nginx poner la IP del
  proxy.
- **Un solo proceso** (`--workers 1`): la base es SQLite y los seguimientos corren dentro del servidor. La base
  (`BASE_DATOS`) tiene que estar en un **volumen**, no en el disco efímero, y con backup diario.
- Un plan gratis que "se duerme" pierde webhooks y seguimientos: no sirve para esto.
- Si se prefiere un cron externo: `TAREAS_EN_SERVIDOR=no` y llamar `POST /admin/api/tareas` cada 5 minutos.

## Datos personales

Son datos personales (Ley 25.326 en Argentina): el formulario pide consentimiento explícito para el contacto
por WhatsApp, la palabra "baja" corta los mensajes y los mensajes de los leads se mandan a un proveedor de IA
externo si se configura uno (avisarlo en la política de privacidad del cliente). La IA no recibe el teléfono
ni el email del lead.

## Estructura

```
leads/
  app.py         servidor: webhooks, formulario, tablero y API
  flujo.py       el embudo: alta, primer contacto, charla, puntaje, aviso, seguimientos, cola del CRM
  fuentes.py     formulario propio, Typeform, Meta Lead Ads (+ lector de la Graph API)
  firmas.py      firmas HMAC de cada fuente
  ia.py          proveedores (Anthropic, OpenAI, falso), prompt y validación del JSON
  verificar.py   primera conexión real con las cuentas del cliente (solo lectura)
  extraccion.py  reglas: montos, urgencia, zona y necesidad (respaldo de la IA)
  negocio.py     negocio.json y el puntaje con motivo
  crm.py         HubSpot, Pipedrive, Google Sheets y CRM falso
  whatsapp.py    Cloud API (textos, plantillas, mensajes y estados del webhook) y cliente falso
  normalizar.py  teléfonos 549, emails y textos
  almacen.py     SQLite: leads, mensajes, eventos (dedupe) y cola del CRM
  config.py, servicios.py, tiempo.py
tests/           224 pruebas
demo.py          recorrido completo sin internet
negocio.json     ejemplo (instalador de aires acondicionados)
APRENDIZAJE.md   lo investigado de cada API, fuentes y trampas
```

## PRIMERA VEZ CON EL CLIENTE

Qué pedirle, en este orden (lo que tarda Meta va primero):

| # | Qué | Quién / dónde | Tarda |
|---|---|---|---|
| 1 | Las 3 plantillas de WhatsApp mandadas a aprobar (textos en la tabla de arriba) | el cliente, en Meta | minutos a 1 día |
| 2 | `WHATSAPP_TOKEN` permanente (usuario del sistema), `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_CUENTA_ID` y `META_APP_SECRET` | Meta Business | 30 min |
| 3 | Si usa anuncios: `META_PAGE_TOKEN` de larga duración con los permisos de Lead Ads | Meta Business | 30 min |
| 4 | Token del CRM (HubSpot app privada / Pipedrive / JSON de Google + planilla compartida) | el cliente | 15 min |
| 5 | Clave de IA con tope de gasto (si quiere IA) | consola del proveedor | 10 min |
| 6 | Servicios, zonas, presupuestos y celular del vendedor para `negocio.json` y `.env` | charla con el cliente | 30 min |

Con eso cargado en `.env`, antes de arrancar el servidor:

```bash
.venv/Scripts/python.exe -m leads.verificar
```

Hace solo pedidos de lectura (no manda mensajes ni crea contactos) a cada servicio que esté activado y dice
`OK`, `AVISO` o `FALTA` con el paso exacto. Revisa: número de WhatsApp y token; las 3 plantillas (existen,
aprobadas, idioma y cantidad de parámetros); token de página de Lead Ads; HubSpot (token, scopes, valores de
`hs_lead_status` de esa cuenta y propiedades extra), Pipedrive (token y acceso a leads), Google Sheets (JSON,
planilla compartida con la cuenta de servicio, API habilitada, pestaña) y el modelo de IA. Si sale todo `OK`:
un lead de prueba por cada fuente (Lead Ads tiene una herramienta de prueba:
developers.facebook.com/tools/lead-ads-testing). Total típico desde que llegan los datos: 1-2 horas.

Al arrancar, un dato absurdo en `negocio.json` o `.env` frena el inicio con el valor a poner, por ejemplo
`VENDEDOR_TELEFONO tiene que ir en formato WhatsApp ... Arreglo: poné VENDEDOR_TELEFONO=5491158973378`.

## CÓMO ADAPTARLO A UN CLIENTE

1. Copiar la carpeta a `trabajos/<id>/`, crear el `.venv` e instalar. Correr `pytest` y `demo.py` para
   confirmar que todo pasa antes de tocar nada.
2. Reescribir `negocio.json`: servicios y zonas con los sinónimos que usan sus clientes, presupuestos mínimo y
   alto, umbrales, tono y mensajes. Si los datos que califican son otros (por ejemplo, inmobiliaria: operación,
   barrio, presupuesto, fecha de mudanza), cambiar `extraccion.py` (preguntas y reglas), `negocio.calificar` y el
   prompt de `ia.py`, y ajustar las pruebas de `test_datos.py`.
3. Mapear los campos de sus formularios con `CAMPOS_EXTRA` (o agregarlos a `fuentes.SINONIMOS`). Mandar un lead
   de prueba de cada fuente y verlo en el tablero.
4. Crear las 3 plantillas en Meta y esperar la aprobación (puede tardar de minutos a un día). Probar primero con
   el número de prueba de Meta.
5. Elegir el CRM y cargar el token. Hacer un lead de prueba y revisar cómo queda en el CRM (estado, nota,
   columnas). Ajustar `ESTADO_HUBSPOT`, el título de Pipedrive o `COLUMNAS_SHEETS` a su forma de trabajar.
6. Elegir IA: `PROVEEDOR_IA=anthropic` u `openai`, modelo verificado en la documentación vigente y tope de gasto
   en la consola del proveedor. Probar 20-30 charlas reales (y algunas trampa) antes de activarlo.
7. Configurar `SEGUIMIENTOS_HORAS`, horario de envío y `VENDEDOR_TELEFONO`.
8. Desplegar con HTTPS y volumen, registrar los webhooks, revisar que no quede ninguna clave en el código
   (`.env` y el JSON de Google fuera de git) y entregar con un mensaje corto que diga qué incluye y qué no.

## Qué preguntarle al cliente

- ¿De dónde llegan los leads hoy (formulario del sitio, Typeform, anuncios de Facebook/Instagram, WhatsApp
  directo)? ¿Cuántos por día?
- ¿Qué datos definen un buen lead para ustedes? ¿Qué presupuesto mínimo atienden? ¿Qué zonas cubren?
- ¿Qué CRM usan (HubSpot, Pipedrive, una planilla)? ¿Qué campos y etapas quieren ver ahí?
- ¿Tienen WhatsApp Business API (Cloud API) o hay que darlo de alta? ¿Con qué número? ¿Quién aprueba las
  plantillas y el gasto de Meta?
- ¿A quién avisamos de los leads calientes y en qué horario? ¿Uno o varios vendedores (reparto)?
- ¿Cuántos seguimientos y cada cuánto? ¿En qué horario se puede escribir?
- ¿Quieren IA (costo por uso) o alcanza con preguntas fijas?
- ¿Tienen política de privacidad publicada que mencione el contacto por WhatsApp?
- ¿Dónde se va a alojar y quién paga el servidor?

## Qué no se probó

- **Ninguna API se probó con cuentas reales** (no hay cuentas): WhatsApp, Meta Lead Ads, Typeform, HubSpot,
  Pipedrive, Google Sheets, Anthropic, OpenAI. Las integraciones se probaron con simuladores y
  `httpx.MockTransport` armados con el formato de la documentación oficial (ver `APRENDIZAJE.md`). La primera
  vez con cada cuenta hay que hacer una prueba punta a punta.
- El tipo `phone_number` dentro del webhook de Typeform no figura en su ejemplo oficial (revisado el 12-12-2026;
  sí en la API de respuestas); igual se aceptan teléfonos en preguntas de texto.
- La categoría que Meta le asigne a cada plantilla depende del texto del cliente.
- Los valores internos de `hs_lead_status` no figuran en la documentación y cada cuenta los puede cambiar:
  `python -m leads.verificar` los lee de la cuenta del cliente y dice cuál cambiar en `ESTADO_HUBSPOT`.
- El despliegue detrás del proxy de un PaaS real (tope por IP con `--forwarded-allow-ips`).
- La IA real puede equivocarse al extraer datos: por eso el puntaje lo calcula el backend y hay derivación.
- No hay reparto entre varios vendedores, ni lectura de audios o imágenes (se le pide al lead que escriba).
- En Pipedrive, una persona ya creada no se actualiza (para no pisar datos cargados a mano); el lead y la nota sí.
- Una sola instancia (SQLite y bloqueos en memoria). Para varias instancias: PostgreSQL y una cola externa.

## Licencia

MIT, ver `LICENSE`.
