# APRENDIZAJE - Leads: formulario web, calificación con IA por WhatsApp y CRM

Investigado el 27-11-2026 en la documentación oficial de cada servicio. Lo que no se pudo confirmar en una página
oficial está marcado como **SIN CONFIRMAR**. Nada de esto se probó contra cuentas reales: las pruebas usan
versiones falsas y `httpx.MockTransport` con el formato que muestra la documentación.

También reutilicé lo aprendido en la guía propia (`conocimiento/`): temas 04 (HMAC), 05 (webhooks, reintentos),
15 (IA en backends), 16 (Sheets) y 17 (teléfonos 549), y el código ya probado de `plano-turnos-whatsapp`
(cliente de WhatsApp) y `plano-chatbot-ia-whatsapp` (proveedores de IA).

## 1. Typeform (webhooks)

- Firma en el encabezado `Typeform-Signature: sha256=<base64(HMAC-SHA256(cuerpo crudo, secreto))>`. Ojo: es
  **base64**, no hex como Meta. Comparar con `hmac.compare_digest` sobre bytes.
- Cuerpo: `event_id`, `event_type: "form_response"`, `form_response` con `form_id`, `token`, `submitted_at`,
  `hidden` (campos ocultos, clave-valor), `definition` y `answers[]`. Cada respuesta: `type`, el valor bajo la clave
  del tipo (`"email": "..."`, `"text": "..."`, `"choice": {"label": ...}`, `"number": ...`) y `field: {id, type, ref}`.
- **Trampa**: identificar las preguntas por `field.ref` (lo define quien arma el formulario y no cambia si se edita
  el título), no por el orden ni por el título. El plano tiene un mapa `TYPEFORM_REFS` editable.
- Reintentos: espera un 2xx en menos de 30 s. Con 404/410 **desactiva el webhook**. Con 429/408/503/423 reintenta
  cada 2-3 min por 10 h; con otros, con espera creciente (de 5 min a 4 h). Lo desactiva también si falla el 100%
  de los envíos (más de 300 en 24 h o 100 en 5 min). => responder rápido, deduplicar por `event_id`, nunca
  devolver 404 a propósito.
- Ojo (revisión 27-11-2026): el ejemplo completo del aviso solo muestra `field.id` y `field.type`; `ref` está
  documentado pero no hay que darlo por seguro. El plano usa `ref` y, si falta, el tipo (email, teléfono).
- **SIN CONFIRMAR**: el tipo `phone_number` dentro del webhook (la página de ejemplo no lo muestra). La API de
  respuestas lo documenta como `"type": "phone_number", "phone_number": "+54..."` (E.164); el plano asume lo mismo y
  además normaliza cualquier formato.
- Fuentes: https://www.typeform.com/developers/webhooks/secure-your-webhooks/ ·
  https://www.typeform.com/developers/webhooks/example-payload/ · https://www.typeform.com/developers/webhooks/ ·
  https://www.typeform.com/developers/responses/JSON-response-explanation/

## 2. Meta Lead Ads (formularios de anuncios de Facebook/Instagram)

- El webhook **no trae los datos del lead**: llega `object: "page"`, `entry[].changes[]` con `field: "leadgen"` y
  `value: {leadgen_id, page_id, form_id, ad_id, adgroup_id, created_time}`. Hay que pedir el lead:
  `GET https://graph.facebook.com/v27.0/{leadgen_id}?fields=field_data,created_time,form_id,ad_id` con un token
  de página. `field_data` = lista de `{name, values[]}` (nombres típicos: `full_name`, `email`, `phone_number`, y las
  preguntas propias con el nombre que les puso el anunciante).
- Firma: `X-Hub-Signature-256: sha256=<hex>` con el App Secret, sobre el cuerpo crudo (igual que WhatsApp).
  Verificación del webhook con `hub.mode=subscribe`, `hub.verify_token`, `hub.challenge`.
- Meta reintenta hasta 36 h si no recibe 200 => deduplicar por `leadgen_id`.
- Permisos: `leads_retrieval` (leer leads), `pages_manage_metadata` (suscribir la página), `pages_show_list`,
  `pages_read_engagement`, `ads_management`, `pages_manage_ads`. Token de página de larga duración. La app tiene que
  estar suscrita a la página (`POST /{page_id}/subscribed_apps?subscribed_fields=leadgen`).
- Versión vista en los ejemplos: **v27.0** (configurable con `GRAPH_VERSION`).
- Trampa: si el token vence o pierde permisos, el webhook sigue llegando pero la lectura falla. El plano **no marca
  el evento como procesado** si la lectura falla (lo borra de la tabla de eventos) para que el reintento de Meta
  vuelva a intentarlo, y lo deja en el log.
- Fuentes: https://developers.facebook.com/docs/marketing-api/guides/lead-ads/retrieving/ ·
  https://developers.facebook.com/docs/graph-api/webhooks/getting-started

## 3. WhatsApp Cloud API

- Enviar: `POST /{PHONE_NUMBER_ID}/messages`. Plantilla: `type: "template"`, `template: {name, language: {code},
  components: [{type: "body", parameters: [{type: "text", text}]}]}`. Solo plantillas en estado APPROVED.
- **Ventana de 24 h**: cada mensaje del usuario la abre/reinicia. Dentro: texto libre. Fuera: solo plantilla. Error
  **131047** = pasaron más de 24 h => mandar plantilla. Consecuencia para este plano: **el primer contacto y los
  seguimientos a un lead que nunca respondió son siempre plantillas**; las preguntas de calificación (texto libre)
  solo después de que el lead contesta.
- **Categoría**: una plantilla utility tiene que ser no promocional y específica del usuario. Un primer contacto
  comercial a un lead casi seguro Meta la clasifica como **marketing** (desde abr-2025 la recategoriza sola). Para
  el aviso al vendedor sí puede ser utility. Esto cambia el costo: presupuestarlo con el cliente.
- Precios: por mensaje entregado desde 1-jul-2025. Desde **1-oct-2026** también se cobran service y utility dentro de
  la ventana (1.000 service gratis por mes por número). Los anuncios click-to-WhatsApp abren una ventana gratis de 7
  días (no implementado aparte).
- Cliente reutilizado de `plano-turnos-whatsapp` (timeout, un solo cliente HTTP, reintentos con backoff + jitter,
  `Retry-After`, error 131047 detectado por código).
- Fuentes: https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/overview.md ·
  https://developers.facebook.com/docs/whatsapp/pricing ·
  https://developers.facebook.com/docs/whatsapp/cloud-api/support/error-codes ·
  https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing/non-template-messages ·
  https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/template-categorization.md

## 4. HubSpot (CRM v3)

- Auth: `Authorization: Bearer <token de app privada>` (scopes `crm.objects.contacts.read/write`).
- Crear: `POST /crm/v3/objects/contacts` `{"properties": {...}}`. Actualizar: `PATCH /crm/v3/objects/contacts/{id}`.
- Upsert por email: `POST /crm/v3/objects/contacts/batch/upsert` con
  `{"inputs": [{"idProperty": "email", "id": "a@b.com", "properties": {...}}]}`. Es lo que usa el plano cuando hay
  email (evita duplicados aunque el contacto lo haya cargado otra persona).
- Sin email: búsqueda `POST /crm/v3/objects/contacts/search` con `filterGroups[].filters[]{propertyName: "phone",
  operator: "EQ", value}`. Trampa: **la búsqueda tarda unos segundos en ver contactos recién creados** y tiene
  límite propio de 5 pedidos/s. Por eso el plano guarda el id de HubSpot (`crm_id`) y después usa PATCH directo.
- Propiedades: el plano usa las estándar (`firstname`, `lastname`, `email`, `phone`, `hs_lead_status`) y, si se
  activa `HUBSPOT_PROPIEDADES_EXTRA`, `lead_puntaje`, `lead_temperatura`, `lead_motivo`, `lead_fuente` (hay que
  **crearlas antes** en HubSpot; si no, HubSpot devuelve 400 "Property does not exist").
- Límites (apps privadas): 100 pedidos / 10 s (Free/Starter), 190 (Pro/Enterprise); diario 250k-1M. 429 con
  `errorType: RATE_LIMIT`. Encabezados `X-HubSpot-RateLimit-*` (la búsqueda no los trae).
- **SIN CONFIRMAR**: que crear con un email repetido devuelva 409 (la doc solo dice que el email es único). El plano
  no depende de eso: usa upsert.
- Ojo: la doc nueva muestra rutas con fecha (`/crm/objects/2026-09/...`); las `/crm/v3/` siguen documentadas en la
  guía de contactos v3. Revisar al momento del trabajo.
- Fuentes: https://developers.hubspot.com/docs/api-reference/crm-contacts-v3/guide ·
  https://developers.hubspot.com/docs/api-reference/search/guide ·
  https://developers.hubspot.com/docs/apps/legacy-apps/private-apps/overview ·
  https://developers.hubspot.com/docs/developer-tooling/platform/usage-guidelines

## 5. Pipedrive

- Auth: encabezado `x-api-token: <token>` (no en la URL, para que no quede en logs).
  **SIN CONFIRMAR** si `?api_token=` está deprecado; igual no se usa.
- Personas en **API v2** (los endpoints v1 de personas quedaron deprecados desde 1-ene-2026):
  `GET /api/v2/persons/search?term=...&fields=phone,email&exact_match=true` y `POST /api/v2/persons` con
  `name`, `emails[{value, primary}]`, `phones[{value, primary}]`. `PATCH /api/v2/persons/{id}` para actualizar.
- Lead: **solo existe en v1**: `POST /api/v1/leads` con `title` y `person_id` (obligatorios), `PATCH /api/v1/leads/{id}`.
  Notas: `POST /api/v1/notes` con `content` y `lead_id`.
- Límites: presupuesto diario de "tokens" por empresa (30.000 × multiplicador del plan × asientos); una búsqueda
  cuesta 40, un GET simple 2. Además ráfagas de 20-120 pedidos cada 2 s. 429 si se pasa. => el plano guarda
  `person_id:lead_id` y no vuelve a buscar.
- Fuentes: https://developers.pipedrive.com/docs/api/v1/Persons · https://developers.pipedrive.com/docs/api/v1/Leads ·
  https://developers.pipedrive.com/changelog/post/deprecation-of-selected-api-v1-endpoints ·
  https://pipedrive.readme.io/docs/core-api-concepts-authentication ·
  https://pipedrive.readme.io/docs/core-api-concepts-rate-limiting

## 6. Google Sheets (como "CRM" simple)

- `POST https://sheets.googleapis.com/v4/spreadsheets/{id}/values/{rango}:append?valueInputOption=RAW&insertDataOption=INSERT_ROWS`
  con `{"values": [[...]]}`. Para actualizar una fila: `PUT .../values/{rango}?valueInputOption=RAW`.
- **RAW, no USER_ENTERED**: con USER_ENTERED un nombre que empieza con `=` se convierte en fórmula (inyección de
  fórmulas). Además el plano antepone `'` a textos que empiezan con `= + - @` por si alguien exporta a CSV.
- Para no duplicar filas: la columna A es el id del lead; se lee `A:A` y si el id ya está se actualiza esa fila
  (la planilla la puede ordenar el cliente a mano: por eso se busca el id y no se guarda el número de fila).
- Cuotas: 60 pedidos/min por usuario por proyecto, 300/min por proyecto; 429 => backoff exponencial.
- Auth: cuenta de servicio (JSON) + compartir la planilla con su email como editor. El token se saca con la
  librería oficial `google-auth` (scope `https://www.googleapis.com/auth/spreadsheets`). **SIN CONFIRMAR** en página
  oficial en esta sesión (es lo que ya usa `plano-google-calendar-sheets`).
- Fuentes: https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets.values/append ·
  https://developers.google.com/workspace/sheets/api/reference/rest/v4/ValueInputOption ·
  https://developers.google.com/workspace/sheets/api/limits

## 7. IA (calificación)

- Diseño de la guía (tema 15): proveedor real (Anthropic / OpenAI) y falso con la misma interfaz; JSON validado con
  Pydantic; "la IA propone, el backend decide". Acá: **la IA solo extrae datos y redacta la próxima pregunta; el
  puntaje lo calcula el backend con reglas fijas** (`negocio.py`), así un lead no puede escribir "poneme 10 puntos".
- Si la IA falla o devuelve algo inválido: se sigue con preguntas fijas (el lead no se queda sin respuesta).
- Modelos por `.env` (los nombres cambian). Topes: `MAX_TOKENS_IA`, `MAX_MENSAJES_DIA` por lead, `MAX_PREGUNTAS`.
- Fuentes: https://docs.anthropic.com/en/api/messages · https://platform.openai.com/docs/api-reference/chat ·
  https://genai.owasp.org/llm-top-10/

## 8. Teléfonos argentinos

- Formato WhatsApp: `549` + área sin 0 + número sin 15 (13 dígitos). El `wa_id` que llega en el webhook es lo más
  confiable. Normalizador copiado de la guía (tema 17) y ampliado: internacionales con `+` se respetan.
- Fuente secundaria (sin página oficial de Meta que lo explique para Argentina): ver tema 17 de la guía.

## 9. Verificación de la revisión (27-11-2026)

Se volvió a leer la documentación oficial de cada punto del README:
- Confirmado: firma y formato de Typeform; aviso `leadgen`, lectura por Graph API, reintentos de 36 h y firma
  `X-Hub-Signature-256` de Meta; **v27.0** es la versión vigente de Graph (salió el 4-11-2026); envío de plantillas
  y códigos 131047, 131026 y 131050 de WhatsApp; upsert por email y búsqueda de HubSpot; `x-api-token`, personas
  v2, leads y notas v1 de Pipedrive (sin deprecar; no hay alta de leads en v2); append/update RAW y cuotas de
  Sheets.
- Corregido en el README: permisos de Meta separados (webhook / lectura, falta `pages_manage_ads`); regla de
  desactivación de Typeform; rutas con fecha de HubSpot (v3 con soporte hasta sep-2027).
- Uvicorn (docs/settings.md del repo oficial): `--proxy-headers` solo confía en `--forwarded-allow-ips`, que por
  defecto es 127.0.0.1. En un PaaS el proxy tiene otra IP: sin `--forwarded-allow-ips` el tope por IP del
  formulario veía a todos como una sola IP. Arreglado en el `Procfile`.
- SIN CONFIRMAR: los valores internos de `hs_lead_status` salvo `IN_PROGRESS` (se ven con
  `GET /crm/v3/properties/0-1/hs_lead_status` en la cuenta del cliente).

## 10. Verificación contra la documentación (12-12-2026) y comando `leads.verificar`

- Typeform, ejemplo oficial del webhook (https://www.typeform.com/developers/webhooks/example-payload/): los tipos
  que aparecen son text, email, date, choices, choice, number, boolean y url. **`phone_number` sigue sin aparecer**
  en el ejemplo; `ref` es opcional ("A name you can use to reference the field"). Sin cambios: se reconoce por
  `ref`, por tipo `phone_number` y por texto. Se confirma con el primer envío real.
- HubSpot `hs_lead_status`: la documentación pública no lista los valores internos (knowledge base de propiedades
  por defecto, búsqueda 12-12-2026). Las etiquetas por defecto son 8 (New, Open, In Progress, Open Deal,
  Unqualified, Attempted to Contact, Connected, Bad Timing) y cada cuenta puede editar los valores internos. En vez
  de adivinar, `python -m leads.verificar` lee `GET /crm/v3/properties/contacts/hs_lead_status`
  (https://developers.hubspot.com/docs/api-reference/crm-properties-v3/core/get-crm-v3-properties-objectType-propertyName)
  y dice qué valor de `ESTADO_HUBSPOT` cambiar por cuál. El changelog de abril 2026 sobre "Customer Agent Lead
  Status" habla de otra propiedad (`hs_customer_agent_lead_status`), no de esta.
- Pipedrive (https://developers.pipedrive.com/docs/api/v1/Leads y /v1/Users): `POST/PATCH /api/v1/leads` siguen sin
  aviso de deprecación y no hay alta de leads en v2; `GET /api/v1/users/me` existe.
- Meta Lead Ads (https://developers.facebook.com/docs/marketing-api/guides/lead-ads/retrieving): `GET
  /v27.0/{lead-id}` devuelve `created_time`, `id`, `ad_id`, `form_id` y `field_data` [{name, values}]; el ejemplo no
  usa `fields` (pedirlos explícito es válido). Permisos: `ads_management`, `leads_retrieval`, `pages_show_list`,
  `pages_read_engagement`, `pages_manage_ads` y, para el webhook, `pages_manage_metadata`; token de página de larga
  duración. Coincide con el código y el README.
- WhatsApp: `GET /{phone-number-id}` devuelve display_phone_number, verified_name, quality_rating
  (https://developers.facebook.com/docs/whatsapp/cloud-api/reference/phone-numbers); plantillas con
  `GET /{waba-id}/message_templates?name=` (permiso whatsapp_business_management; status APPROVED, PENDING,
  REJECTED...) (https://developers.facebook.com/docs/graph-api/reference/whats-app-business-account/message_templates/).
  Errores de Graph: `{"error": {message, type, code, error_subcode, fbtrace_id}}`; 190 token vencido, 10 y 200-299
  permisos, 4 y 17 límites (https://developers.facebook.com/docs/graph-api/guides/error-handling).
- Anthropic: `claude-haiku-5-5` existe (https://platform.claude.com/docs/en/about-claude/models/overview).
  `GET /v1/models/{id}` devuelve `lifecycle` (active, deprecated, retired); errores
  `{"type": "error", "error": {"type": "not_found_error" ...}}` (https://platform.claude.com/docs/en/api/errors).
  `anthropic-version: 2023-06-01` sigue válido (la nueva 2026-10-21 quita `temperature`/`top_p`/`top_k`, que este
  plano no manda) (https://platform.claude.com/docs/en/api/versioning).
- Google Sheets: `GET /v4/spreadsheets/{id}` con máscara `fields`, scope spreadsheets o spreadsheets.readonly
  (https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets/get).
- Nada de lo verificado obligó a cambiar el código de las integraciones. Lo que se agregó es el comando
  `python -m leads.verificar` (solo GET) y la validación de `negocio.json` y `.env` con "Arreglo: poné ...".

## Qué no pude confirmar / no probé

- Ninguna API se probó con cuenta real (no hay cuentas): Typeform, Meta Lead Ads, WhatsApp, HubSpot, Pipedrive,
  Sheets, Anthropic, OpenAI.
- `phone_number` en el webhook de Typeform; 409 de HubSpot; deprecación de `api_token` de Pipedrive.
- Cómo aprueba Meta (utility o marketing) las plantillas concretas del cliente: depende del texto.
