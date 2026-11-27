"""Arma todas las piezas a partir de la configuración (un solo lugar para el servidor, la demo y las pruebas)."""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import negocio as negocio_mod
from .almacen import Almacen
from .config import Config
from .crm import ErrorCRM, crear_crm
from .flujo import Embudo
from .fuentes import LectorFalso, LectorMeta, campos_extra
from .ia import Entrevistador, crear_proveedor
from .negocio import Negocio
from .tiempo import ahora_utc
from .whatsapp import ClienteFalso, ClienteWhatsApp

log = logging.getLogger("leads")


@dataclass
class Servicios:
    config: Config
    zona: ZoneInfo
    negocio: Negocio
    almacen: Almacen
    embudo: Embudo
    whatsapp: object
    lector_meta: object
    crm: object
    campos_extra: dict
    reloj: Callable[[], datetime]


def armar(config: Config | None = None, whatsapp=None, crm=None, proveedor_ia=None, lector_meta=None,
          reloj: Callable[[], datetime] | None = None, sin_crm: bool = False) -> Servicios:
    config = config or Config.desde_entorno()
    config.validar()
    try:
        zona = ZoneInfo(config.zona_horaria)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"ZONA_HORARIA desconocida: {config.zona_horaria!r} (ej. America/Argentina/Buenos_Aires)") from None
    negocio = negocio_mod.cargar(config.negocio)
    almacen = Almacen(config.base_datos)
    if whatsapp is None:
        if config.whatsapp_token and config.whatsapp_phone_number_id:
            whatsapp = ClienteWhatsApp(config.whatsapp_token, config.whatsapp_phone_number_id, config.graph_version,
                                       config.graph_url)
        else:
            log.warning("Sin WHATSAPP_TOKEN / WHATSAPP_PHONE_NUMBER_ID: los mensajes NO se envían (se ven en el log)")
            whatsapp = ClienteFalso()
    if lector_meta is None:
        lector_meta = (LectorMeta(config.meta_page_token, config.graph_version, config.graph_url)
                       if config.meta_page_token else LectorFalso())
    if crm is None and not sin_crm:
        try:
            crm = crear_crm(config)
        except ErrorCRM as e:
            raise ValueError(f"CRM={config.crm}: {e}") from None
    entrevistador = Entrevistador(proveedor_ia or crear_proveedor(config, negocio), negocio, config.max_tokens_ia)
    embudo = Embudo(config, negocio, almacen, whatsapp, entrevistador, crm, zona)
    return Servicios(config, zona, negocio, almacen, embudo, whatsapp, lector_meta, crm,
                     campos_extra(config.campos_extra), reloj or ahora_utc)
