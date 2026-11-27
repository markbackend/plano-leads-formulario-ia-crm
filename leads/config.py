"""Configuración por variables de entorno (.env). Cada variable está explicada en .env.example."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
CRMS = ("ninguno", "hubspot", "pipedrive", "sheets")
PROVEEDORES_IA = ("falso", "anthropic", "openai")


def _entero(nombre: str, defecto: int, minimo: int | None = None, maximo: int | None = None) -> int:
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        return defecto
    try:
        numero = int(valor)
    except ValueError:
        raise ValueError(f"La variable {nombre} tiene que ser un número entero (vale {valor!r})") from None
    if (minimo is not None and numero < minimo) or (maximo is not None and numero > maximo):
        raise ValueError(f"La variable {nombre} tiene que estar entre {minimo} y {maximo} (vale {numero})")
    return numero


def _si(nombre: str, defecto: bool) -> bool:
    valor = os.environ.get(nombre, "").strip().lower()
    if not valor:
        return defecto
    return valor in ("1", "si", "sí", "true", "yes")


def _lista_horas(nombre: str, defecto: tuple[int, ...]) -> tuple[int, ...]:
    valor = os.environ.get(nombre, "").strip()
    if not valor:
        return defecto
    try:
        horas = tuple(int(x) for x in valor.replace(" ", "").split(",") if x)
    except ValueError:
        raise ValueError(f"{nombre} tiene que ser una lista de horas separadas por coma, ej. 24,72") from None
    if not horas or any(h < 1 or h > 24 * 30 for h in horas) or list(horas) != sorted(set(horas)):
        raise ValueError(f"{nombre}: horas crecientes, sin repetir, entre 1 y 720 (vale {valor!r})")
    return horas


def _ruta(valor: str) -> Path:
    ruta = Path(valor)
    return ruta if ruta.is_absolute() else RAIZ / ruta


@dataclass
class Config:
    # Negocio
    negocio: Path = RAIZ / "negocio.json"
    base_datos: Path = RAIZ / "datos" / "leads.db"
    zona_horaria: str = "America/Argentina/Buenos_Aires"
    # Entrada de leads
    formulario_secreto: str = ""          # firma HMAC del webhook JSON del formulario propio
    typeform_secreto: str = ""
    meta_app_secret: str = ""             # firma de los avisos de Meta (Lead Ads y WhatsApp, misma app)
    meta_verify_token: str = ""
    meta_page_token: str = ""             # para leer el lead completo (Graph API)
    formulario_publico: bool = True       # página /formulario servida por este sistema
    max_formularios_ip_hora: int = 10
    campos_extra: str = ""                # nombres de campo propios del cliente: "barrio_obra=zona,rubro=necesidad"
    pais_telefono: str = "54"             # código de país para teléfonos escritos sin +
    # WhatsApp Cloud API
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    graph_version: str = "v27.0"
    graph_url: str = "https://graph.facebook.com"
    plantilla_primer_contacto: str = "primer_contacto_lead"
    plantilla_seguimiento: str = "seguimiento_lead"
    plantilla_aviso_vendedor: str = "aviso_lead_caliente"
    idioma_plantillas: str = "es_AR"
    vendedor_telefono: str = ""
    leads_desde_whatsapp: bool = True     # quien escribe directo al WhatsApp también es un lead
    # Seguimientos
    seguimientos_horas: tuple[int, ...] = (24, 72)
    hora_envio_desde: int = 9
    hora_envio_hasta: int = 20
    tareas_cada_min: int = 5
    tareas_en_servidor: bool = True
    # IA
    proveedor_ia: str = "falso"
    anthropic_api_key: str = ""
    anthropic_modelo: str = "claude-haiku-5-5"
    anthropic_url: str = "https://api.anthropic.com"
    openai_api_key: str = ""
    openai_modelo: str = "gpt-4.1-mini"
    openai_url: str = "https://api.openai.com"
    timeout_ia: int = 25
    max_tokens_ia: int = 400
    max_preguntas: int = 8                # mensajes del lead antes de cerrar la calificación con lo que haya
    max_mensajes_dia: int = 40            # tope de mensajes del lead por día que pasan por la IA (costo)
    # CRM
    crm: str = "ninguno"
    hubspot_token: str = ""
    hubspot_url: str = "https://api.hubapi.com"
    hubspot_propiedades_extra: bool = False   # mandar lead_puntaje / lead_motivo... (crearlas antes en HubSpot)
    pipedrive_token: str = ""
    pipedrive_url: str = "https://api.pipedrive.com"
    sheets_id: str = ""
    sheets_hoja: str = "Leads"
    google_credenciales: Path | None = None
    # Panel
    admin_clave: str = ""
    modo_demo: bool = False

    @classmethod
    def desde_entorno(cls, archivo_env: str | Path | None = RAIZ / ".env") -> "Config":
        if archivo_env:
            load_dotenv(archivo_env, override=False)
        e = lambda nombre, defecto="": os.environ.get(nombre, "").strip() or defecto  # noqa: E731
        credenciales = e("GOOGLE_CREDENCIALES")
        config = cls(
            negocio=_ruta(e("NEGOCIO_JSON", "negocio.json")),
            base_datos=_ruta(e("BASE_DATOS", "datos/leads.db")),
            zona_horaria=e("ZONA_HORARIA", "America/Argentina/Buenos_Aires"),
            formulario_secreto=e("FORMULARIO_SECRETO"),
            typeform_secreto=e("TYPEFORM_SECRETO"),
            meta_app_secret=e("META_APP_SECRET"),
            meta_verify_token=e("META_VERIFY_TOKEN"),
            meta_page_token=e("META_PAGE_TOKEN"),
            formulario_publico=_si("FORMULARIO_PUBLICO", True),
            max_formularios_ip_hora=_entero("MAX_FORMULARIOS_IP_HORA", 10, 1, 10_000),
            campos_extra=e("CAMPOS_EXTRA"),
            pais_telefono=e("PAIS_TELEFONO", "54").lstrip("+"),
            whatsapp_token=e("WHATSAPP_TOKEN"),
            whatsapp_phone_number_id=e("WHATSAPP_PHONE_NUMBER_ID"),
            graph_version=e("GRAPH_VERSION", "v27.0"),
            graph_url=e("GRAPH_URL", "https://graph.facebook.com").rstrip("/"),
            plantilla_primer_contacto=e("PLANTILLA_PRIMER_CONTACTO", "primer_contacto_lead"),
            plantilla_seguimiento=e("PLANTILLA_SEGUIMIENTO", "seguimiento_lead"),
            plantilla_aviso_vendedor=e("PLANTILLA_AVISO_VENDEDOR", "aviso_lead_caliente"),
            idioma_plantillas=e("IDIOMA_PLANTILLAS", "es_AR"),
            vendedor_telefono=e("VENDEDOR_TELEFONO"),
            leads_desde_whatsapp=_si("LEADS_DESDE_WHATSAPP", True),
            seguimientos_horas=_lista_horas("SEGUIMIENTOS_HORAS", (24, 72)),
            hora_envio_desde=_entero("HORA_ENVIO_DESDE", 9, 0, 23),
            hora_envio_hasta=_entero("HORA_ENVIO_HASTA", 20, 1, 24),
            tareas_cada_min=_entero("TAREAS_CADA_MIN", 5, 1, 1440),
            tareas_en_servidor=_si("TAREAS_EN_SERVIDOR", True),
            proveedor_ia=e("PROVEEDOR_IA", "falso").lower(),
            anthropic_api_key=e("ANTHROPIC_API_KEY"),
            anthropic_modelo=e("ANTHROPIC_MODELO", "claude-haiku-5-5"),
            anthropic_url=e("ANTHROPIC_URL", "https://api.anthropic.com"),
            openai_api_key=e("OPENAI_API_KEY"),
            openai_modelo=e("OPENAI_MODELO", "gpt-4.1-mini"),
            openai_url=e("OPENAI_URL", "https://api.openai.com"),
            timeout_ia=_entero("TIMEOUT_IA", 25, 3, 120),
            max_tokens_ia=_entero("MAX_TOKENS_IA", 400, 100, 4000),
            max_preguntas=_entero("MAX_PREGUNTAS", 8, 2, 50),
            max_mensajes_dia=_entero("MAX_MENSAJES_DIA", 40, 5, 1000),
            crm=e("CRM", "ninguno").lower(),
            hubspot_token=e("HUBSPOT_TOKEN"),
            hubspot_url=e("HUBSPOT_URL", "https://api.hubapi.com"),
            hubspot_propiedades_extra=_si("HUBSPOT_PROPIEDADES_EXTRA", False),
            pipedrive_token=e("PIPEDRIVE_TOKEN"),
            pipedrive_url=e("PIPEDRIVE_URL", "https://api.pipedrive.com"),
            sheets_id=e("SHEETS_ID"),
            sheets_hoja=e("SHEETS_HOJA", "Leads"),
            google_credenciales=_ruta(credenciales) if credenciales else None,
            admin_clave=e("ADMIN_CLAVE"),
            modo_demo=_si("MODO_DEMO", False),
        )
        config.validar()
        return config

    def validar(self) -> None:
        if self.crm not in CRMS:
            raise ValueError(f"CRM tiene que ser uno de {', '.join(CRMS)} (vale {self.crm!r})")
        if self.proveedor_ia not in PROVEEDORES_IA:
            raise ValueError(f"PROVEEDOR_IA tiene que ser uno de {', '.join(PROVEEDORES_IA)} (vale {self.proveedor_ia!r})")
        if self.hora_envio_desde >= self.hora_envio_hasta:
            raise ValueError("HORA_ENVIO_DESDE tiene que ser menor que HORA_ENVIO_HASTA")

    def problemas(self) -> list[str]:
        """Lo que falta para usarlo de verdad (se muestra en /salud y al arrancar)."""
        faltan = []
        if not (self.whatsapp_token and self.whatsapp_phone_number_id):
            faltan.append("WHATSAPP_TOKEN y WHATSAPP_PHONE_NUMBER_ID: sin ellos no se envía nada (solo log)")
        if not self.meta_app_secret:
            faltan.append("META_APP_SECRET: sin él se rechazan los avisos de WhatsApp y de Lead Ads")
        if not self.formulario_secreto:
            faltan.append("FORMULARIO_SECRETO: sin él se rechaza el webhook JSON del formulario")
        if not self.vendedor_telefono:
            faltan.append("VENDEDOR_TELEFONO: no se avisa de los leads calientes")
        if self.proveedor_ia == "falso":
            faltan.append("PROVEEDOR_IA=falso: la calificación usa reglas simples, no una IA")
        if self.crm == "ninguno":
            faltan.append("CRM=ninguno: los leads quedan solo en la base y el tablero")
        if not self.admin_clave:
            faltan.append("ADMIN_CLAVE: el tablero /admin queda deshabilitado")
        elif len(self.admin_clave) < 12:
            faltan.append("ADMIN_CLAVE: usar 12 caracteres o más")
        return faltan
