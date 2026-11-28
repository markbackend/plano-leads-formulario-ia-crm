"""Servidor: webhooks (formulario, Typeform, Meta Lead Ads + WhatsApp), formulario público, tablero /admin con
clave, API JSON y tareas periódicas (seguimientos, reintentos, CRM).

Arrancar:  .venv/Scripts/python.exe -m uvicorn leads.app:crear_app_por_defecto --factory --port 8000
"""

import asyncio
import base64
import hashlib
import hmac
import html
import json
import logging
import secrets
import threading
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Literal
from urllib.parse import urlencode

from fastapi import BackgroundTasks, Depends, FastAPI, Form, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import firmas, fuentes
from .almacen import ESTADOS, TEMPERATURAS
from .fuentes import ErrorMeta, FormularioIn, LeadEntrante
from .servicios import Servicios, armar
from .tiempo import de_texto
from .whatsapp import Entrante, leer_estados, leer_mensajes
from .estilo import ESTILO_BASE

log = logging.getLogger("leads.app")

MAX_CUERPO = 1_000_000  # bytes: los avisos pesan pocos KB


class MensajeDemo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    telefono: str = Field("5491100000001", pattern=r"^\+?\d{8,15}$")
    texto: str = Field(..., min_length=1, max_length=1000)
    nombre: str | None = Field("Lead demo", max_length=80)


class CambioLead(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accion: Literal["pausar_bot", "reanudar_bot", "reenviar_crm", "marcar_baja"]


class Limitador:
    """Tope de envíos del formulario público por IP y por hora (en memoria: alcanza para una instancia)."""

    def __init__(self, maximo: int, ventana: float = 3600):
        self.maximo, self.ventana = maximo, ventana
        self._marcas: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def permitir(self, clave: str, ahora: float | None = None) -> bool:
        ahora = time.monotonic() if ahora is None else ahora
        with self._lock:
            marcas = self._marcas[clave]
            while marcas and ahora - marcas[0] > self.ventana:
                marcas.popleft()
            if len(marcas) >= self.maximo:
                return False
            marcas.append(ahora)
            if len(self._marcas) > 10_000:  # que no crezca sin fin
                for k in [k for k, v in self._marcas.items() if not v][:5_000]:
                    del self._marcas[k]
            return True


def crear_app(servicios: Servicios | None = None, iniciar_tareas: bool | None = None) -> FastAPI:
    s = servicios or armar()
    config = s.config
    if iniciar_tareas is None:
        iniciar_tareas = config.tareas_en_servidor
    csrf = hmac.new((config.admin_clave or secrets.token_hex(16)).encode(), b"csrf-panel-leads", hashlib.sha256).hexdigest()[:32]
    limitador = Limitador(config.max_formularios_ip_hora)

    @asynccontextmanager
    async def ciclo_de_vida(_app: FastAPI):
        tarea = asyncio.create_task(_bucle_tareas(s)) if iniciar_tareas else None
        yield
        if tarea:
            tarea.cancel()

    app = FastAPI(title="Leads: formulario, calificación por WhatsApp y CRM", version="1.0.0", lifespan=ciclo_de_vida,
                  description="Recibe leads (formulario propio, Typeform, Meta Lead Ads), los califica por WhatsApp con IA "
                              "y los guarda en el CRM (HubSpot, Pipedrive o Google Sheets).")
    app.state.servicios = s

    @app.middleware("http")
    async def encabezados_seguridad(request: Request, siguiente):
        id_pedido = uuid.uuid4().hex[:12]
        try:
            respuesta = await siguiente(request)
        except Exception:  # noqa: BLE001 - nunca mostrar detalles internos
            log.exception("Error no controlado en %s %s (pedido %s)", request.method, request.url.path, id_pedido)
            respuesta = JSONResponse({"detail": "Error interno", "pedido": id_pedido}, status_code=500)
        respuesta.headers.setdefault("X-Content-Type-Options", "nosniff")
        respuesta.headers.setdefault("X-Pedido", id_pedido)
        if request.url.path.startswith(("/admin", "/formulario")):
            respuesta.headers.setdefault("X-Frame-Options", "DENY")
            respuesta.headers.setdefault("Cache-Control", "no-store")
            respuesta.headers.setdefault("Content-Security-Policy",
                                         "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")
        return respuesta

    @app.exception_handler(RequestValidationError)
    async def _validacion(_: Request, e: RequestValidationError):
        errores = [{"campo": ".".join(str(x) for x in err.get("loc", [])[1:]), "error": err.get("msg", "")}
                   for err in e.errors()]
        return JSONResponse({"detail": "Datos inválidos", "errores": errores}, status_code=422)

    async def cuerpo_limitado(request: Request) -> bytes:
        largo = request.headers.get("content-length") or "0"
        if not largo.isdigit():
            raise HTTPException(400, "Content-Length inválido")
        if int(largo) > MAX_CUERPO:
            raise HTTPException(413, "Cuerpo demasiado grande")
        cuerpo = await request.body()
        if len(cuerpo) > MAX_CUERPO:
            raise HTTPException(413, "Cuerpo demasiado grande")
        return cuerpo

    def procesar_lead(entrante: LeadEntrante) -> None:
        try:
            resultado = s.embudo.recibir(entrante, s.reloj())
            log.info("Lead %s (%s): %s", resultado["lead_id"], entrante.fuente, resultado["estado"])
        except Exception:  # noqa: BLE001 - se registra; el proveedor ya recibió su 2xx
            log.exception("Error procesando un lead de %s (%s)", entrante.fuente, entrante.id_externo)
            s.almacen.olvidar_evento(entrante.fuente, entrante.id_externo)

    def procesar_mensajes(mensajes: list[Entrante]) -> None:
        for m in mensajes:
            try:
                s.embudo.mensaje(m, s.reloj())
            except Exception:  # noqa: BLE001 - un mensaje con error no frena a los demás
                log.exception("Error procesando el mensaje %s de %s", m.id, m.telefono)

    def aceptar(entrante: LeadEntrante, tareas: BackgroundTasks) -> dict:
        if not entrante.telefono and not entrante.email:
            raise HTTPException(422, "; ".join(entrante.problemas) or "Falta teléfono o email")
        if not s.almacen.evento_nuevo(entrante.fuente, entrante.id_externo, s.reloj()):
            return {"ok": True, "duplicado": True}
        tareas.add_task(procesar_lead, entrante)
        return {"ok": True, "duplicado": False, "avisos": entrante.problemas}

    # ------------------------------------------------------------------ públicos
    @app.get("/salud")
    def salud():
        return {"estado": "ok", "whatsapp": "real" if type(s.whatsapp).__name__ != "ClienteFalso" else "sin enviar",
                "ia": config.proveedor_ia, "crm": config.crm, "configuracion_completa": not config.problemas()}

    @app.post("/webhooks/formulario", status_code=202)
    async def webhook_formulario(request: Request, tareas: BackgroundTasks,
                                 firma: str | None = Header(None, alias="X-Firma")):
        """JSON firmado desde el sitio del cliente. Ver README ("Formulario propio") para calcular la firma."""
        cuerpo = await cuerpo_limitado(request)
        if not firmas.formulario_valida(cuerpo, firma, config.formulario_secreto, s.reloj()):
            log.warning("Formulario con firma inválida o vencida rechazado")
            raise HTTPException(401, "Firma inválida o vencida")
        try:
            datos = FormularioIn.model_validate(fuentes.json_seguro(cuerpo))
        except ValueError as e:
            raise HTTPException(422, f"Datos inválidos: {str(e)[:300]}") from None
        # Sin 'id', el id del evento sale de la firma (incluye la hora) + el cuerpo: un reenvío del mismo pedido se
        # descarta, pero la misma persona que vuelve a llenar el formulario otro día entra de nuevo.
        return aceptar(fuentes.desde_formulario(datos, (firma or "").encode() + b"|" + cuerpo, config.pais_telefono),
                       tareas)

    @app.post("/webhooks/typeform")
    async def webhook_typeform(request: Request, tareas: BackgroundTasks,
                               firma: str | None = Header(None, alias="Typeform-Signature")):
        cuerpo = await cuerpo_limitado(request)
        if not firmas.typeform_valida(cuerpo, firma, config.typeform_secreto):
            log.warning("Aviso de Typeform con firma inválida rechazado")
            raise HTTPException(401, "Firma inválida")
        try:
            entrante = fuentes.desde_typeform(fuentes.json_seguro(cuerpo), s.campos_extra, config.pais_telefono)
        except ValueError:
            raise HTTPException(400, "JSON inválido") from None
        if not entrante:
            return {"ok": True, "ignorado": True}
        if not entrante.telefono and not entrante.email:
            # 2xx igual: un 4xx haría que Typeform reintente o desactive el webhook por un formulario mal armado.
            log.warning("Typeform %s sin teléfono ni email (%s): revisar los ref del formulario o CAMPOS_EXTRA",
                        entrante.id_externo, entrante.problemas)
            return {"ok": False, "motivo": "sin teléfono ni email"}
        return aceptar(entrante, tareas)

    @app.get("/webhooks/meta", response_class=PlainTextResponse)
    def verificar_meta(modo: str = Query("", alias="hub.mode"), token: str = Query("", alias="hub.verify_token"),
                       desafio: str = Query("", alias="hub.challenge", max_length=200)):
        if modo == "subscribe" and config.meta_verify_token and \
                secrets.compare_digest(token.encode(), config.meta_verify_token.encode()):
            return desafio
        raise HTTPException(403, "Token de verificación incorrecto")

    @app.post("/webhooks/meta")
    async def webhook_meta(request: Request, tareas: BackgroundTasks,
                           firma: str | None = Header(None, alias="X-Hub-Signature-256")):
        """Avisos de Meta: Lead Ads (object=page, field=leadgen) y WhatsApp (object=whatsapp_business_account)."""
        cuerpo = await cuerpo_limitado(request)
        secretos = [x.strip() for x in config.meta_app_secret.split(",") if x.strip()]  # una o dos apps de Meta
        if not any(firmas.meta_valida(cuerpo, firma, secreto) for secreto in secretos):
            log.warning("Aviso de Meta con firma inválida rechazado")
            raise HTTPException(401, "Firma inválida")
        try:
            aviso = fuentes.json_seguro(cuerpo)
        except ValueError:
            raise HTTPException(400, "JSON inválido") from None
        es_whatsapp = aviso.get("object") == "whatsapp_business_account"
        mensajes = leer_mensajes(aviso) if es_whatsapp else []
        if mensajes:
            tareas.add_task(procesar_mensajes, mensajes)
        for estado in (leer_estados(aviso) if es_whatsapp else []):
            if estado.estado == "failed":
                tareas.add_task(s.embudo.estado_envio, estado, s.reloj())
        leads, marcados = 0, []
        for item in fuentes.avisos_leadgen(aviso):
            if not s.almacen.evento_nuevo("meta", item["leadgen_id"], s.reloj()):
                continue
            marcados.append(item["leadgen_id"])
            try:  # se lee ANTES de responder: si falla, un 503 hace que Meta reintente (hasta 36 h)
                lead_graph = await asyncio.to_thread(s.lector_meta.obtener, item["leadgen_id"])
            except ErrorMeta as e:
                # Con un error FastAPI no corre las tareas ya agregadas: se olvidan TODOS los leads de este aviso
                # para que el reintento de Meta los vuelva a procesar (si no, los anteriores se perdían).
                for leadgen_id in marcados:
                    s.almacen.olvidar_evento("meta", leadgen_id)
                log.error("No se pudo leer el lead %s de Meta: %s", item["leadgen_id"], e)
                raise HTTPException(503, "No se pudo leer el lead; reintentar") from None
            entrante = fuentes.desde_meta(lead_graph, item, s.campos_extra, config.pais_telefono)
            if entrante.telefono or entrante.email:
                tareas.add_task(procesar_lead, entrante)
                leads += 1
            else:
                log.warning("Lead de Meta %s sin teléfono ni email: %s", item["leadgen_id"], entrante.problemas)
        return {"ok": True, "mensajes": len(mensajes), "leads": leads}

    # ------------------------------------------------------------------ formulario público
    if config.formulario_publico:
        @app.get("/formulario", response_class=HTMLResponse)
        def formulario():
            return _pagina(f"Contacto - {s.negocio.nombre}", _html_formulario(s))

        @app.post("/formulario", response_class=HTMLResponse)
        def formulario_enviar(request: Request, tareas: BackgroundTasks,
                              nombre: str = Form("", max_length=120), telefono: str = Form("", max_length=40),
                              email: str = Form("", max_length=254), servicio: str = Form("", max_length=200),
                              zona: str = Form("", max_length=120), mensaje: str = Form("", max_length=2000),
                              consentimiento: str = Form(""), sitio_web: str = Form("", max_length=200)):
            ip = request.client.host if request.client else "?"
            if sitio_web:  # campo trampa: invisible para personas, los bots lo completan
                log.info("Formulario descartado por campo trampa (ip %s)", ip)
                return _pagina("Gracias", "<p>Recibimos tus datos. Te escribimos por WhatsApp.</p>")
            if not limitador.permitir(ip):
                return HTMLResponse(_pagina("Demasiados envíos", "<p>Probá de nuevo en un rato.</p>"), status_code=429)
            if not consentimiento:
                return HTMLResponse(_pagina("Falta un dato", "<p>Para escribirte necesitamos que aceptes que te contactemos."
                                            " <a href='/formulario'>Volver</a></p>"), status_code=422)
            try:
                datos = FormularioIn(nombre=nombre, telefono=telefono, email=email or None, servicio=servicio or None,
                                     zona=zona or None, mensaje=mensaje, consentimiento=True, origen="formulario-publico")
            except ValidationError:
                return HTMLResponse(_pagina("Revisá los datos", "<p><a href='/formulario'>Volver</a></p>"), status_code=422)
            entrante = fuentes.desde_formulario(datos, f"{ip}|{telefono}|{email}|{uuid.uuid4()}".encode(),
                                                config.pais_telefono)
            if not entrante.telefono:
                motivo = "; ".join(entrante.problemas) or "Falta el teléfono"
                return HTMLResponse(_pagina("Revisá el teléfono", f"<p>{_e(motivo)}</p><p><a href='/formulario'>Volver</a></p>"),
                                    status_code=422)
            aceptar(entrante, tareas)
            return _pagina("Gracias", "<p>Recibimos tus datos. En unos minutos te escribimos por WhatsApp.</p>")

    # ------------------------------------------------------------------ autenticación del tablero
    def _clave_de(authorization: str | None, permitir_basic: bool) -> str:
        if authorization and authorization.startswith("Bearer "):
            return authorization.removeprefix("Bearer ").strip()
        if permitir_basic and authorization and authorization.startswith("Basic "):
            try:
                return base64.b64decode(authorization.removeprefix("Basic "), validate=True).decode().split(":", 1)[1]
            except (ValueError, IndexError, UnicodeDecodeError):
                return ""
        return ""

    def _controlar(clave: str) -> None:
        if not config.admin_clave:
            raise HTTPException(503, "Tablero deshabilitado: falta ADMIN_CLAVE en el .env")
        if not clave or not secrets.compare_digest(clave.encode(), config.admin_clave.encode()):
            raise HTTPException(401, "No autorizado", headers={"WWW-Authenticate": 'Basic realm="leads", charset="UTF-8"'})

    def admin_web(authorization: str | None = Header(None)) -> None:
        _controlar(_clave_de(authorization, permitir_basic=True))

    def admin_api(authorization: str | None = Header(None)) -> None:
        _controlar(_clave_de(authorization, permitir_basic=False))

    def _lead_o_404(lead_id: int) -> dict:
        lead = s.almacen.lead(lead_id)
        if not lead:
            raise HTTPException(404, "No existe ese lead")
        return lead

    def _aplicar(lead_id: int, accion: str) -> dict:
        lead, ahora = _lead_o_404(lead_id), s.reloj()
        if accion == "pausar_bot":
            lead = s.almacen.actualizar(lead_id, ahora, bot_pausado=1)
        elif accion == "reanudar_bot":
            if lead["estado"] == "baja":
                raise HTTPException(409, "El lead pidió la baja: no se reanuda el bot")
            # Un lead derivado vuelve a la charla (si no, el bot seguía callado aunque se lo "reanudara").
            cambios = {"estado": "calificando"} if lead["estado"] == "derivado" else {}
            lead = s.almacen.actualizar(lead_id, ahora, bot_pausado=0, **cambios)
        elif accion == "marcar_baja":
            lead = s.almacen.actualizar(lead_id, ahora, estado="baja", bot_pausado=1)
        if accion in ("reenviar_crm", "marcar_baja") and s.crm:
            s.almacen.encolar_crm(lead_id, ahora)
        return _publico(s.almacen.lead(lead_id))

    # ------------------------------------------------------------------ API JSON
    @app.get("/admin/api/leads", dependencies=[Depends(admin_api)])
    def api_leads(estado: str | None = Query(None), temperatura: str | None = Query(None),
                  buscar: str | None = Query(None, max_length=100), orden: Literal["id", "creado", "puntaje", "actualizado"] = "id",
                  desde_id: int | None = Query(None, ge=1), limite: int = Query(50, ge=1, le=200)):
        if estado and estado not in ESTADOS:
            raise HTTPException(422, f"estado tiene que ser uno de: {', '.join(ESTADOS)}")
        if temperatura and temperatura not in TEMPERATURAS:
            raise HTTPException(422, f"temperatura tiene que ser una de: {', '.join(TEMPERATURAS)}")
        filas = s.almacen.listar(estado, temperatura, buscar, orden, desde_id, limite)
        siguiente = filas[-1]["id"] if len(filas) == limite and orden == "id" else None
        return {"leads": [_publico(f) for f in filas], "siguiente_desde_id": siguiente}

    @app.get("/admin/api/leads/{lead_id}", dependencies=[Depends(admin_api)])
    def api_lead(lead_id: int):
        lead = _lead_o_404(lead_id)
        return {**_publico(lead), "mensajes": s.almacen.mensajes(lead_id, 100)}

    @app.post("/admin/api/leads/{lead_id}/acciones", dependencies=[Depends(admin_api)])
    def api_accion(lead_id: int, cambio: CambioLead):
        return _aplicar(lead_id, cambio.accion)

    @app.get("/admin/api/resumen", dependencies=[Depends(admin_api)])
    def api_resumen():
        return s.almacen.contar_por()

    @app.post("/admin/api/tareas", dependencies=[Depends(admin_api)])
    def api_tareas():
        """Corre ya las tareas periódicas (útil con TAREAS_EN_SERVIDOR=no y un cron externo)."""
        return s.embudo.tareas(s.reloj())

    # ------------------------------------------------------------------ tablero HTML
    @app.get("/admin", include_in_schema=False)
    def admin_raiz():
        return RedirectResponse("/admin/leads", status_code=303)

    @app.get("/admin/leads", response_class=HTMLResponse, dependencies=[Depends(admin_web)], include_in_schema=False)
    def tablero(estado: str = Query("", max_length=30), temperatura: str = Query("", max_length=30),
                buscar: str = Query("", max_length=100), desde_id: int | None = Query(None, ge=1)):
        estado = estado if estado in ESTADOS else ""
        temperatura = temperatura if temperatura in TEMPERATURAS else ""
        filas = s.almacen.listar(estado or None, temperatura or None, buscar or None, "id", desde_id, 50)
        resumen = s.almacen.contar_por()
        tarjetas = " ".join(f"<span class='etiqueta'>{_e(_legible(k))}: {v}</span>" for k, v in resumen["por_temperatura"].items())
        cuerpo_filas = "".join(
            f"<tr class='{_e(f['temperatura'] or '')}'><td><a href='/admin/leads/{f['id']}'>{f['id']}</a></td>"
            f"<td>{_e(_local(f['creado'], s))}</td><td>{_e(f['nombre'] or '-')}</td>"
            f"<td>{_e('+' + f['telefono'] if f['telefono'] else '')}<br><small>{_e(f['email'] or '')}</small></td>"
            f"<td>{_e(f['fuente'])}</td><td>{_e(_legible(f['estado']))}{' (bot pausado)' if f['bot_pausado'] else ''}</td>"
            f"<td>{_e(f['temperatura'] or '-')} {'' if f['puntaje'] is None else _e(f['puntaje']) + '/10'}</td>"
            f"<td><small>{_e(f['motivo'][:140])}</small></td><td>{_e(f['crm_estado'])}</td></tr>" for f in filas)
        opciones = lambda valores, actual: "".join(  # noqa: E731
            f"<option value='{_e(v)}'{' selected' if v == actual else ''}>{_e(_legible(v) or 'todos')}</option>" for v in ("", *valores))
        siguiente = (f"<p><a href='/admin/leads?{urlencode({'estado': estado, 'temperatura': temperatura, 'buscar': buscar, 'desde_id': filas[-1]['id']})}'>"
                     "Más viejos &rarr;</a></p>") if len(filas) == 50 else ""
        cuerpo = (f"<p>Total: {resumen['total']} · {tarjetas}</p>"
                  f"<form method='get'><label>Estado <select name='estado'>{opciones(ESTADOS, estado)}</select></label> "
                  f"<label>Temperatura <select name='temperatura'>{opciones(TEMPERATURAS, temperatura)}</select></label> "
                  f"<label>Buscar <input name='buscar' value='{_e(buscar)}' maxlength='100'></label> <button>Filtrar</button></form>"
                  "<table><tr><th>#</th><th>Llegó</th><th>Nombre</th><th>Contacto</th><th>Fuente</th><th>Estado</th>"
                  "<th>Puntaje</th><th>Motivo</th><th>CRM</th></tr>"
                  + (cuerpo_filas or "<tr><td colspan=9>No hay leads con esos filtros</td></tr>") + "</table>" + siguiente
                  + f"<p><small>Horas en {_e(config.zona_horaria)}.</small></p>")
        return _pagina(f"Leads de {s.negocio.nombre}", cuerpo)

    @app.get("/admin/leads/{lead_id}", response_class=HTMLResponse, dependencies=[Depends(admin_web)], include_in_schema=False)
    def tablero_lead(lead_id: int, aviso: str = Query("", max_length=200)):
        lead = _lead_o_404(lead_id)
        datos = s.embudo._datos(lead)
        charla = "".join(
            f"<li class='{_e(m['direccion'])}'><small>{_e(_local(m['fecha'], s))}</small> "
            f"<b>{'Lead' if m['direccion'] == 'entrante' else 'Bot'}:</b> {_e(m['texto'])}</li>"
            for m in s.almacen.mensajes(lead_id, 100))
        acciones = "".join(
            f"<form method='post' action='/admin/leads/{lead_id}/acciones' class='en-linea'>"
            f"<input type='hidden' name='csrf' value='{csrf}'><button name='accion' value='{a}'>{n}</button></form> "
            for a, n in (("reanudar_bot", "Reanudar bot") if lead["bot_pausado"] else ("pausar_bot", "Pausar bot (lo atiendo yo)"),
                         ("reenviar_crm", "Reenviar al CRM"), ("marcar_baja", "Marcar baja")))
        detalle = "".join(f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>" for k, v in (
            ("Nombre", lead["nombre"]), ("Teléfono", "+" + lead["telefono"] if lead["telefono"] else "-"),
            ("Email", lead["email"] or "-"), ("Fuente", f"{lead['fuente']} {lead['fuente_detalle']}"),
            ("Mensaje inicial", lead["mensaje_inicial"] or "-"), ("Estado", lead["estado"]),
            ("Puntaje", f"{lead['temperatura'] or '-'} {lead['puntaje'] if lead['puntaje'] is not None else '-'}/10"),
            ("Motivo", lead["motivo"] or "-"), ("Necesidad", datos.get("necesidad") or "-"), ("Zona", datos.get("zona") or "-"),
            ("Urgencia", datos.get("urgencia") or "-"),
            ("Presupuesto", datos.get("presupuesto_monto") or datos.get("presupuesto_texto") or "-"),
            ("Seguimientos enviados", lead["seguimientos"]), ("Veces que llegó", lead["veces_recibido"]),
            ("CRM", f"{lead['crm_estado']} {lead['crm_id'] or ''}"), ("Consentimiento", "sí" if lead["consentimiento"] else "no")))
        cuerpo = ((f"<p class='aviso'>{_e(aviso)}</p>" if aviso else "") + "<p><a href='/admin/leads'>&larr; Volver</a></p>"
                  + f"<table>{detalle}</table><p>{acciones}</p><h2>Charla</h2><ul class='charla'>{charla or '<li>Sin mensajes</li>'}</ul>")
        return _pagina(f"Lead {lead_id}", cuerpo)

    @app.post("/admin/leads/{lead_id}/acciones", dependencies=[Depends(admin_web)], include_in_schema=False)
    def tablero_accion(lead_id: int, accion: str = Form(...), csrf_form: str = Form("", alias="csrf")):
        if not secrets.compare_digest(csrf_form.encode(), csrf.encode()):
            raise HTTPException(403, "Formulario vencido o de otro sitio: recargá la página")
        try:
            CambioLead(accion=accion)
        except ValidationError:
            raise HTTPException(422, "Acción inválida") from None
        try:
            _aplicar(lead_id, accion)
            mensaje = {"pausar_bot": "Bot pausado: el lead queda para vos.", "reanudar_bot": "Bot reanudado.",
                       "reenviar_crm": "Se reenvía al CRM en la próxima pasada.", "marcar_baja": "Marcado como baja."}[accion]
        except HTTPException as e:
            if e.status_code == 404:
                raise
            mensaje = str(e.detail)
        return RedirectResponse(f"/admin/leads/{lead_id}?{urlencode({'aviso': mensaje})}", status_code=303)

    # ------------------------------------------------------------------ modo demo
    if config.modo_demo:
        log.warning("MODO_DEMO activo: POST /demo/whatsapp simula mensajes sin pasar por Meta. No usar en producción.")

        @app.post("/demo/whatsapp")
        def demo_whatsapp(m: MensajeDemo):
            entrante = Entrante(f"demo-{uuid.uuid4().hex}", m.telefono.lstrip("+"), m.texto, nombre=m.nombre)
            return {"respuestas": s.embudo.mensaje(entrante, s.reloj())}

    return app


# ---------------------------------------------------------------------- ayudas
def _e(valor) -> str:
    return html.escape(str(valor if valor is not None else ""), quote=True)


def _local(utc: str | None, s: Servicios) -> str:
    return de_texto(utc).astimezone(s.zona).strftime("%d/%m %H:%M") if utc else ""


def _publico(lead: dict) -> dict:
    datos = json.loads(lead.get("datos") or "{}")
    return {"id": lead["id"], "nombre": lead["nombre"], "telefono": lead["telefono"], "email": lead["email"],
            "fuente": lead["fuente"], "fuente_detalle": lead["fuente_detalle"], "estado": lead["estado"],
            "puntaje": lead["puntaje"], "temperatura": lead["temperatura"], "motivo": lead["motivo"],
            "datos": {k: v for k, v in datos.items() if not k.startswith("_")}, "bot_pausado": bool(lead["bot_pausado"]),
            "seguimientos": lead["seguimientos"], "crm_estado": lead["crm_estado"], "crm_id": lead["crm_id"],
            "consentimiento": bool(lead["consentimiento"]), "veces_recibido": lead["veces_recibido"],
            "creado": lead["creado"], "actualizado": lead["actualizado"]}


def _html_formulario(s: Servicios) -> str:
    servicios = "".join(f"<option>{_e(x.nombre)}</option>" for x in s.negocio.servicios)
    return (f"<p>{_e(s.negocio.descripcion)}</p><form method='post' action='/formulario'>"
            "<label>Nombre <input name='nombre' maxlength='120' required></label>"
            "<label>WhatsApp (con código de área) <input name='telefono' maxlength='40' required placeholder='11 5897-3378'></label>"
            "<label>Email (opcional) <input type='email' name='email' maxlength='254'></label>"
            f"<label>¿Qué necesitás? <select name='servicio'><option value=''>Elegí una opción</option>{servicios}</select></label>"
            "<label>Barrio o localidad <input name='zona' maxlength='120'></label>"
            "<label>Mensaje <textarea name='mensaje' maxlength='2000' rows='3'></textarea></label>"
            "<label class='trampa' aria-hidden='true'>No completar <input name='sitio_web' tabindex='-1' autocomplete='off'></label>"
            "<label><input type='checkbox' name='consentimiento' value='si' required> Acepto que me contacten por WhatsApp "
            "para responder esta consulta.</label><button>Enviar</button></form>")


def _legible(valor: str | None) -> str:
    """Valores internos (sin_calificar) como los lee una persona (sin calificar)."""
    return (valor or "").replace("_", " ")


def _pagina(titulo: str, cuerpo: str) -> str:
    return f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{_e(titulo)}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:1100px;margin:20px auto;padding:0 16px;color:#222}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:6px;text-align:left;vertical-align:top}}
tr.caliente{{background:#fdecea}}tr.tibio{{background:#fff7d6}}tr.frio{{background:#eef3fb}}
.en-linea{{display:inline}}.aviso{{background:#fff7d6;padding:8px;border-radius:6px}}
form label{{display:block;margin:8px 0}}input,select,textarea{{font:inherit;max-width:100%}}
form[method=get] label{{display:inline-block;margin-right:8px}}.trampa{{position:absolute;left:-5000px}}
.charla{{list-style:none;padding:0}}.charla li{{padding:4px 8px;margin:4px 0;border-radius:6px}}
.charla .entrante{{background:#f1f1f1}}.charla .saliente{{background:#e7f5ea;margin-left:40px}}small{{color:#666}}{ESTILO_BASE}</style></head>
<body><h1>{_e(titulo)}</h1>{cuerpo}</body></html>"""


async def _bucle_tareas(s: Servicios) -> None:
    """Contactos pendientes, seguimientos, avisos y CRM cada TAREAS_CADA_MIN minutos."""
    espera = max(1, s.config.tareas_cada_min) * 60
    while True:
        try:
            cuenta = await asyncio.to_thread(s.embudo.tareas, s.reloj())
            if any(cuenta.values()):
                log.info("Tareas: %s", cuenta)
        except Exception:  # noqa: BLE001 - que un error no apague el bucle
            log.exception("Falló la pasada de tareas")
        await asyncio.sleep(espera)


def crear_app_por_defecto() -> FastAPI:
    """Punto de entrada para uvicorn (--factory)."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        servicios = armar()
    except ValueError as e:  # configuración o negocio.json con errores: mensaje claro en vez de un traceback
        log.error("No se pudo arrancar: %s", e)
        raise SystemExit(1) from None
    for problema in servicios.config.problemas():
        log.warning("Configuración: %s", problema)
    return crear_app(servicios)
