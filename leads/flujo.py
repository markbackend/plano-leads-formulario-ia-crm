"""El embudo: alta del lead -> primer contacto (plantilla) -> charla de calificación -> puntaje -> aviso al
vendedor -> CRM. Más las tareas periódicas: reintentar contactos, seguimientos con tope y sincronizar el CRM.

Reglas de WhatsApp que condicionan el diseño (ver APRENDIZAJE.md):
- A un lead que nunca escribió solo se le puede mandar PLANTILLA (primer contacto y seguimientos).
- Texto libre solo dentro de las 24 h desde el último mensaje del lead.
"""

import json
import logging
import re
import threading
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from . import extraccion
from .almacen import Almacen
from .config import Config
from .crm import CRM, ErrorCRM
from .fuentes import LeadEntrante
from .ia import Entrevistador
from .negocio import Negocio, calificar
from .normalizar import DatoInvalido, nombre as limpiar_nombre, sin_acentos, telefono_ar
from .tiempo import a_texto, de_texto
from .whatsapp import Entrante, ErrorWhatsApp, Estado, Plantilla, Texto

log = logging.getLogger("leads.flujo")

VENTANA = timedelta(hours=24)
MAX_INTENTOS_ENVIO = 5
MAX_INTENTOS_CRM = 8
# Errores de WhatsApp que no se arreglan reintentando (número sin WhatsApp, inválido, bloqueado...).
ERRORES_DEFINITIVOS = {131026, 131021, 131030, 131050, 100}
# "baja" o "stop" solos, o un pedido explícito. La palabra suelta dentro de una frase NO ("la temperatura no baja",
# "planta baja"): cortaría el bot a clientes reales.
_BAJA = re.compile(r"^\W*(baja|stop|basta)\W*$|"
                   r"\b(de baja|la baja|no me (escriban|escribas|escriban mas|escribas mas|molesten|interesa)|"
                   r"no quiero (que me escriban|mas mensajes)|dejen de escribir(me)?|borr(a|en) mi numero)\b")
_PIDE_PERSONA = re.compile(r"\b(hablar|atienda|atender|comunicar|pasame|pasar) (con )?(una |un |a una |a un |alguna )?"
                           r"(persona|humano|asesor|asesora|vendedor|vendedora|alguien)\b")
_PREGUNTA_DE = {"zona": r"barrio|localidad|zona|donde", "urgencia": r"cuando|urgencia|plazo|apuro",
                "presupuesto": r"presupuesto|monto|cuanto", "necesidad": r"necesit|servicio|que busc"}


class Embudo:
    def __init__(self, config: Config, negocio: Negocio, almacen: Almacen, whatsapp, entrevistador: Entrevistador,
                 crm: CRM | None, zona: ZoneInfo):
        self.config, self.negocio, self.almacen, self.wa = config, negocio, almacen, whatsapp
        self.entrevistador, self.crm, self.zona = entrevistador, crm, zona
        self._locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
        self._locks_guardia = threading.Lock()

    def _lock(self, clave: str) -> threading.Lock:
        with self._locks_guardia:
            return self._locks[clave]

    # ------------------------------------------------------------------ alta
    def recibir(self, entrante: LeadEntrante, ahora: datetime) -> dict:
        """Registra (o fusiona) el lead y, si es nuevo y tiene WhatsApp, le manda el primer mensaje."""
        if not entrante.telefono and not entrante.email:
            raise DatoInvalido("; ".join(entrante.problemas) or "El lead no trae teléfono ni email")
        datos = extraccion.desde_formulario(entrante.campos, self.negocio)
        alta = self.almacen.registrar({
            "telefono": entrante.telefono, "email": entrante.email, "nombre": entrante.nombre,
            "fuente": entrante.fuente, "fuente_detalle": entrante.fuente_detalle, "mensaje": entrante.mensaje,
            "consentimiento": entrante.consentimiento, "datos": datos}, ahora)
        lead = alta.lead
        if alta.aviso:
            log.warning("Lead %s: %s", lead["id"], alta.aviso)
        if not alta.nuevo and lead["estado"] == "sin_respuesta" and lead["telefono"] and not lead["bot_pausado"]:
            # Había dejado de responder y volvió a pedir información: se lo vuelve a contactar desde cero.
            log.info("Lead %s volvió por %s después de no responder: se lo recontacta", lead["id"], entrante.fuente)
            lead = self.almacen.actualizar(lead["id"], ahora, estado="nuevo", seguimientos=0, ultimo_contacto=None,
                                           contactado_en=None, intentos_envio=0)
        elif not alta.nuevo:
            log.info("Lead %s repetido (vino de nuevo por %s): no se duplica ni se vuelve a escribir",
                     lead["id"], entrante.fuente)
        # Si el formulario ya trajo todo, se califica sin charla (el vendedor recibe el aviso igual).
        if lead["estado"] in ("nuevo", "sin_whatsapp") and not extraccion.faltantes(self._datos(lead)):
            lead = self._calificar(lead, ahora, cerrar=True)
        if lead["estado"] == "nuevo" or (lead["estado"] == "calificado" and alta.nuevo and lead["telefono"]):
            lead = self.contactar(lead, ahora)
        self._encolar_crm(lead["id"], ahora)
        return {"lead_id": lead["id"], "nuevo": alta.nuevo, "estado": lead["estado"], "aviso": alta.aviso,
                "problemas": entrante.problemas}

    def contactar(self, lead: dict, ahora: datetime) -> dict:
        """Primer mensaje: plantilla aprobada (el lead todavía no abrió la ventana de 24 h)."""
        with self._lock(lead["telefono"]):
            lead = self.almacen.lead(lead["id"]) or lead
            if lead["estado"] not in ("nuevo", "error_envio", "calificado") or lead["bot_pausado"] or lead["ultimo_contacto"]:
                return lead
            salida = Plantilla(lead["telefono"], self.config.plantilla_primer_contacto, self.config.idioma_plantillas,
                               (_primer_nombre(lead), self.negocio.nombre))
            try:
                wamid = self.wa.enviar(salida)
            except ErrorWhatsApp as e:
                intentos = lead["intentos_envio"] + 1
                definitivo = e.codigo in ERRORES_DEFINITIVOS or intentos >= MAX_INTENTOS_ENVIO
                estado = "sin_whatsapp" if definitivo else "error_envio"
                if lead["estado"] == "calificado":
                    estado = "calificado"
                log.error("Lead %s: no se pudo enviar el primer mensaje (%s); queda en %s", lead["id"], e, estado)
                return self.almacen.actualizar(lead["id"], ahora, estado=estado, intentos_envio=intentos)
            self.almacen.guardar_mensaje(lead["id"], "saliente", f"[plantilla {salida.nombre}]", ahora, wamid)
            nuevo_estado = "calificado" if lead["estado"] == "calificado" else "contactado"
            return self.almacen.actualizar(lead["id"], ahora, estado=nuevo_estado, ultimo_contacto=a_texto(ahora),
                                           contactado_en=a_texto(ahora), intentos_envio=lead["intentos_envio"] + 1)

    # ------------------------------------------------------------------ mensajes del lead
    def mensaje(self, m: Entrante, ahora: datetime) -> list[str]:
        """Procesa un mensaje de WhatsApp. Devuelve los textos enviados (para logs, demo y pruebas)."""
        try:
            # El wa_id ya viene en formato internacional: con "+" no se confunde un número extranjero con uno local.
            telefono = telefono_ar("+" + m.telefono.lstrip("+")) or m.telefono
        except DatoInvalido:
            telefono = m.telefono
        with self._lock(telefono):
            lead = self.almacen.lead_por_telefono(telefono)
            if not lead:
                if not self.config.leads_desde_whatsapp:
                    log.info("Mensaje de %s que no es un lead: ignorado (LEADS_DESDE_WHATSAPP=no)", telefono)
                    return []
                lead = self.almacen.registrar({"telefono": telefono, "nombre": limpiar_nombre(m.nombre),
                                               "fuente": "whatsapp", "mensaje": m.texto[:1000]}, ahora).lead
                self._encolar_crm(lead["id"], ahora)
            if not self.almacen.guardar_mensaje(lead["id"], "entrante", m.texto or f"[{m.tipo}]", ahora, m.id):
                return []  # Meta reintentó el mismo aviso
            lead = self.almacen.sumar_mensaje_lead(lead["id"], ahora)
            if _BAJA.search(sin_acentos(m.texto)):
                return self._baja(lead, ahora)
            if lead["bot_pausado"] or lead["estado"] in ("derivado", "baja", "calificado", "sin_respuesta"):
                if lead["estado"] == "sin_respuesta":  # volvió a aparecer: se retoma la calificación
                    self.almacen.actualizar(lead["id"], ahora, estado="calificando")
                    return self._charla(self.almacen.lead(lead["id"]), m, ahora)
                return []  # lo atiende una persona (queda en el tablero)
            if self.almacen.mensajes_entrantes_desde(lead["id"], ahora - timedelta(days=1)) > self.config.max_mensajes_dia:
                log.warning("Lead %s pasó el tope de %d mensajes por día: no se llama a la IA", lead["id"],
                            self.config.max_mensajes_dia)
                return []
            return self._charla(lead, m, ahora)

    def _charla(self, lead: dict, m: Entrante, ahora: datetime) -> list[str]:
        if not m.texto.strip():
            return self._enviar_texto(lead, "Por ahora solo puedo leer texto. ¿Me lo escribís?", ahora)
        datos = self._datos(lead)
        preguntando = datos.pop("_preguntando", None)
        historial = [{"role": "user" if x["direccion"] == "entrante" else "assistant", "content": x["texto"]}
                     for x in self.almacen.mensajes(lead["id"], 16) if not x["texto"].startswith("[")]
        turno = self.entrevistador.siguiente(datos, historial, preguntando)
        datos.update({k: v for k, v in turno.datos.items() if v not in (None, "")})
        lead = self.almacen.actualizar(lead["id"], ahora, estado="calificando", datos=datos)
        # La regla del backend también deriva: si la IA está caída (preguntas fijas) o no lo detectó.
        if turno.derivar or _PIDE_PERSONA.search(sin_acentos(m.texto)):
            return self._derivar(lead, ahora, "pidió hablar con una persona")
        falta = extraccion.faltantes(datos)
        if not falta or lead["mensajes_lead"] >= self.config.max_preguntas:
            lead = self._calificar(lead, ahora, cerrar=True)
            cierre = self.negocio.mensaje("mensaje_cierre_frio" if lead["temperatura"] == "frio" else "mensaje_cierre")
            enviados = self._enviar_texto(lead, cierre, ahora) if cierre else []
            self._encolar_crm(lead["id"], ahora)
            return enviados
        respuesta = turno.respuesta or extraccion.PREGUNTAS[falta[0]]
        datos["_preguntando"] = next((f for f in falta if re.search(_PREGUNTA_DE[f], sin_acentos(respuesta))), falta[0])
        self.almacen.actualizar(lead["id"], ahora, datos=datos)
        return self._enviar_texto(lead, respuesta, ahora)

    def _baja(self, lead: dict, ahora: datetime) -> list[str]:
        enviados = self._enviar_texto(lead, self.negocio.mensaje("mensaje_baja"), ahora) if lead["estado"] != "baja" else []
        self.almacen.actualizar(lead["id"], ahora, estado="baja", bot_pausado=1)
        self._encolar_crm(lead["id"], ahora)
        log.info("Lead %s pidió la baja: no se le escribe más", lead["id"])
        return enviados

    def _derivar(self, lead: dict, ahora: datetime, motivo: str) -> list[str]:
        lead = self._calificar(lead, ahora, cerrar=False)
        lead = self.almacen.actualizar(lead["id"], ahora, estado="derivado", bot_pausado=1)
        enviados = self._enviar_texto(lead, self.negocio.mensaje("mensaje_derivar"), ahora)
        self.avisar_vendedor(lead, ahora, motivo)
        self._encolar_crm(lead["id"], ahora)
        return enviados

    def _calificar(self, lead: dict, ahora: datetime, cerrar: bool) -> dict:
        c = calificar(self.negocio, self._datos(lead))
        campos = {"puntaje": c.puntaje, "temperatura": c.temperatura, "motivo": c.motivo}
        if cerrar:
            campos["estado"] = "calificado"
        lead = self.almacen.actualizar(lead["id"], ahora, **campos)
        log.info("Lead %s calificado: %s (%d/10) - %s", lead["id"], c.temperatura, c.puntaje, c.motivo)
        if cerrar and c.temperatura == "caliente":
            self.avisar_vendedor(lead, ahora)
        return self.almacen.lead(lead["id"])

    def _enviar_texto(self, lead: dict, texto: str, ahora: datetime) -> list[str]:
        if not texto or not lead["telefono"]:
            return []
        try:
            wamid = self.wa.enviar(Texto(lead["telefono"], texto))
        except ErrorWhatsApp as e:
            log.error("Lead %s: no se pudo enviar la respuesta: %s", lead["id"], e)
            return []
        self.almacen.guardar_mensaje(lead["id"], "saliente", texto, ahora, wamid)
        self.almacen.actualizar(lead["id"], ahora, ultimo_contacto=a_texto(ahora))
        return [texto]

    def estado_envio(self, e: Estado, ahora: datetime) -> None:
        """Meta avisa después que un mensaje no se entregó (número sin WhatsApp, plantilla pausada...)."""
        if e.estado != "failed":
            return
        lead = self.almacen.lead_de_mensaje(e.wamid)
        if not lead:
            return
        log.error("Lead %s: Meta no entregó el mensaje %s (código %s)", lead["id"], e.wamid, e.codigo_error)
        if e.codigo_error in ERRORES_DEFINITIVOS and lead["estado"] in ("contactado", "nuevo", "error_envio"):
            self.almacen.actualizar(lead["id"], ahora, estado="sin_whatsapp")
            self._encolar_crm(lead["id"], ahora)

    # ------------------------------------------------------------------ vendedor
    def avisar_vendedor(self, lead: dict, ahora: datetime, motivo: str = "") -> bool:
        """Un único aviso por lead (plantilla: el vendedor puede no tener la ventana abierta)."""
        if not self.config.vendedor_telefono:
            return False
        if not self.almacen.marcar_vendedor_avisado(lead["id"], ahora):
            return False
        temperatura = f"{lead['temperatura'] or 'sin calificar'} {lead['puntaje'] if lead['puntaje'] is not None else '-'}/10"
        salida = Plantilla(self.config.vendedor_telefono, self.config.plantilla_aviso_vendedor, self.config.idioma_plantillas,
                           (lead["nombre"] or "Sin nombre", "+" + lead["telefono"] if lead["telefono"] else lead["email"] or "-",
                            temperatura, (motivo or lead["motivo"] or "-")[:300]))
        try:
            self.wa.enviar(salida)
            return True
        except ErrorWhatsApp as e:
            log.error("No se pudo avisar al vendedor del lead %s: %s (se reintenta en la próxima pasada)", lead["id"], e)
            self.almacen.desmarcar_vendedor_avisado(lead["id"])
            return False

    # ------------------------------------------------------------------ tareas periódicas
    def tareas(self, ahora: datetime) -> dict:
        cuenta = {"contactados": 0, "seguimientos": 0, "sin_respuesta": 0, "avisos_vendedor": 0, "crm_ok": 0, "crm_error": 0}
        for lead in self.almacen.leads_sin_contactar():
            if self.contactar(lead, ahora)["estado"] == "contactado":
                cuenta["contactados"] += 1
        for lead in self.almacen.calientes_sin_aviso():
            cuenta["avisos_vendedor"] += int(self.avisar_vendedor(lead, ahora))
        for lead in self.almacen.leads_para_seguimiento():
            resultado = self.seguimiento(lead, ahora)
            if resultado in cuenta:
                cuenta[resultado] += 1
        ok, error = self.sincronizar_crm(ahora)
        cuenta["crm_ok"], cuenta["crm_error"] = ok, error
        return cuenta

    def en_horario(self, ahora: datetime) -> bool:
        local = ahora.astimezone(self.zona)
        return self.config.hora_envio_desde <= local.hour < self.config.hora_envio_hasta

    def seguimiento(self, lead: dict, ahora: datetime) -> str:
        """Manda el próximo seguimiento si corresponde. Tope = cantidad de SEGUIMIENTOS_HORAS."""
        horas = self.config.seguimientos_horas
        base = max(de_texto(x) for x in (lead["ultimo_mensaje_lead"], lead["contactado_en"] or lead["creado"]) if x)
        hechos = lead["seguimientos"]
        if hechos >= len(horas):
            ultimo = de_texto(lead["ultimo_contacto"]) if lead["ultimo_contacto"] else base
            if ahora - max(ultimo, base) >= VENTANA:
                self.almacen.actualizar(lead["id"], ahora, estado="sin_respuesta")
                self._encolar_crm(lead["id"], ahora)
                return "sin_respuesta"
            return ""
        if ahora - base < timedelta(hours=horas[hechos]) or not self.en_horario(ahora):
            return ""
        with self._lock(lead["telefono"]):
            if not self.almacen.marcar_seguimiento(lead["id"], hechos, ahora):
                return ""  # otro proceso lo mandó
            ventana_abierta = lead["ultimo_mensaje_lead"] and ahora - de_texto(lead["ultimo_mensaje_lead"]) < VENTANA
            datos = self._datos(lead)
            falta = extraccion.faltantes(datos)
            try:
                if ventana_abierta and falta:
                    texto = "Te escribo de nuevo por tu consulta. " + extraccion.PREGUNTAS[datos.get("_preguntando") or falta[0]]
                    wamid = self.wa.enviar(Texto(lead["telefono"], texto))
                else:
                    texto = f"[plantilla {self.config.plantilla_seguimiento}]"
                    wamid = self.wa.enviar(Plantilla(lead["telefono"], self.config.plantilla_seguimiento,
                                                     self.config.idioma_plantillas, (_primer_nombre(lead), self.negocio.nombre)))
            except ErrorWhatsApp as e:
                log.error("Lead %s: falló el seguimiento %d: %s", lead["id"], hechos + 1, e)
                return ""
            self.almacen.guardar_mensaje(lead["id"], "saliente", texto, ahora, wamid)
            return "seguimientos"

    def sincronizar_crm(self, ahora: datetime) -> tuple[int, int]:
        if not self.crm:
            return 0, 0
        ok = error = 0
        for pendiente in self.almacen.crm_pendientes(ahora):
            lead = self.almacen.lead(pendiente["lead_id"])
            if not lead:
                continue
            try:
                crm_id = self.crm.guardar({**lead, "datos": self._datos(lead)})
            except ErrorCRM as e:
                if e.crm_id_parcial:  # lo que ya se creó en el CRM antes del error: el reintento no lo duplica
                    self.almacen.actualizar(lead["id"], ahora, crm_id=e.crm_id_parcial)
                intentos = self.almacen.crm_fallo(lead["id"], str(e), ahora,
                                                  MAX_INTENTOS_CRM if e.reintentable else 1)
                log.error("CRM %s: lead %s no sincronizado (intento %d): %s", self.crm.nombre, lead["id"], intentos, e)
                error += 1
                continue
            except Exception as e:  # noqa: BLE001 - un error raro de un adaptador no frena la cola
                self.almacen.crm_fallo(lead["id"], repr(e), ahora, MAX_INTENTOS_CRM)
                log.exception("CRM %s: error inesperado con el lead %s", self.crm.nombre, lead["id"])
                error += 1
                continue
            self.almacen.crm_listo(lead["id"], crm_id, ahora, pendiente["proximo"])
            ok += 1
        return ok, error

    # ------------------------------------------------------------------ ayudas
    def _encolar_crm(self, lead_id: int, ahora: datetime) -> None:
        if self.crm:
            self.almacen.encolar_crm(lead_id, ahora)

    @staticmethod
    def _datos(lead: dict) -> dict:
        try:
            datos = json.loads(lead.get("datos") or "{}")
        except (TypeError, json.JSONDecodeError):
            datos = {}
        return {k: v for k, v in datos.items() if not k.startswith("_")} | (
            {"_preguntando": datos["_preguntando"]} if datos.get("_preguntando") else {})


def _primer_nombre(lead: dict) -> str:
    """Parámetro {{1}} de las plantillas ('Hola {{1}}, ...'). Sin nombre: 'qué tal' (Meta rechaza parámetros vacíos)."""
    return (lead.get("nombre") or "").split(" ")[0] or "qué tal"
