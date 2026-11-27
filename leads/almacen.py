"""Base SQLite: leads (sin duplicados por teléfono ni email), mensajes, eventos de webhooks y cola del CRM.

Una conexión por operación, WAL y busy_timeout; las altas que deduplican van en BEGIN IMMEDIATE para que dos
webhooks simultáneos del mismo lead no creen dos filas.
"""

import json
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .tiempo import a_texto

ESTADOS = ("nuevo", "contactado", "calificando", "calificado", "derivado", "sin_respuesta", "baja",
           "sin_whatsapp", "error_envio")
TEMPERATURAS = ("caliente", "tibio", "frio")

ESQUEMA = """
CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY,
    telefono TEXT UNIQUE,
    email TEXT UNIQUE,
    nombre TEXT NOT NULL DEFAULT '',
    fuente TEXT NOT NULL,
    fuente_detalle TEXT NOT NULL DEFAULT '',
    mensaje_inicial TEXT NOT NULL DEFAULT '',
    consentimiento INTEGER NOT NULL DEFAULT 0,
    estado TEXT NOT NULL DEFAULT 'nuevo',
    datos TEXT NOT NULL DEFAULT '{}',
    puntaje INTEGER,
    temperatura TEXT,
    motivo TEXT NOT NULL DEFAULT '',
    mensajes_lead INTEGER NOT NULL DEFAULT 0,
    seguimientos INTEGER NOT NULL DEFAULT 0,
    intentos_envio INTEGER NOT NULL DEFAULT 0,
    ultimo_mensaje_lead TEXT,
    ultimo_contacto TEXT,
    contactado_en TEXT,
    bot_pausado INTEGER NOT NULL DEFAULT 0,
    vendedor_avisado TEXT,
    crm_id TEXT,
    crm_estado TEXT NOT NULL DEFAULT 'pendiente',
    veces_recibido INTEGER NOT NULL DEFAULT 1,
    creado TEXT NOT NULL,
    actualizado TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS leads_estado ON leads(estado, id);
CREATE INDEX IF NOT EXISTS leads_temperatura ON leads(temperatura, id);
CREATE TABLE IF NOT EXISTS mensajes (
    id INTEGER PRIMARY KEY,
    lead_id INTEGER NOT NULL REFERENCES leads(id),
    direccion TEXT NOT NULL CHECK (direccion IN ('entrante', 'saliente')),
    texto TEXT NOT NULL,
    wamid TEXT UNIQUE,
    fecha TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS mensajes_lead ON mensajes(lead_id, id);
CREATE TABLE IF NOT EXISTS eventos (
    fuente TEXT NOT NULL,
    id_externo TEXT NOT NULL,
    recibido TEXT NOT NULL,
    PRIMARY KEY (fuente, id_externo)
);
CREATE TABLE IF NOT EXISTS crm_cola (
    lead_id INTEGER PRIMARY KEY REFERENCES leads(id),
    intentos INTEGER NOT NULL DEFAULT 0,
    proximo TEXT NOT NULL,
    ultimo_error TEXT NOT NULL DEFAULT ''
);
"""

COLUMNAS_ORDEN = {"id": "id", "creado": "creado", "puntaje": "puntaje", "actualizado": "actualizado"}
MAX_POR_PAGINA = 200


@dataclass
class Alta:
    lead: dict
    nuevo: bool
    aviso: str = ""   # ej.: el email ya pertenece a otro lead


class Almacen:
    def __init__(self, ruta: Path):
        self.ruta = Path(ruta)
        self.ruta.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conexion() as c:
            c.executescript(ESQUEMA)

    @contextmanager
    def _conexion(self):
        c = sqlite3.connect(self.ruta, timeout=10, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA busy_timeout=10000")
        try:
            yield c
        finally:
            c.close()

    @contextmanager
    def _transaccion(self):
        with self._lock, self._conexion() as c:
            c.execute("BEGIN IMMEDIATE")
            try:
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise

    # ------------------------------------------------------------------ eventos (dedupe de webhooks)
    def evento_nuevo(self, fuente: str, id_externo: str, ahora: datetime) -> bool:
        """True la primera vez que llega ese id; False si es un reintento del proveedor."""
        with self._transaccion() as c:
            cur = c.execute("INSERT OR IGNORE INTO eventos (fuente, id_externo, recibido) VALUES (?, ?, ?)",
                            (fuente, str(id_externo)[:200], a_texto(ahora)))
            return cur.rowcount == 1

    def olvidar_evento(self, fuente: str, id_externo: str) -> None:
        """Si el procesamiento falló, se borra para que el reintento del proveedor vuelva a entrar."""
        with self._transaccion() as c:
            c.execute("DELETE FROM eventos WHERE fuente = ? AND id_externo = ?", (fuente, str(id_externo)[:200]))

    # ------------------------------------------------------------------ leads
    def registrar(self, datos: dict, ahora: datetime) -> Alta:
        """Alta o fusión: si el teléfono o el email ya existen, se completa ese lead en vez de crear otro."""
        telefono, email = datos.get("telefono"), datos.get("email")
        if not telefono and not email:
            raise ValueError("El lead necesita teléfono o email")
        momento = a_texto(ahora)
        with self._transaccion() as c:
            por_tel = c.execute("SELECT * FROM leads WHERE telefono = ?", (telefono,)).fetchone() if telefono else None
            por_mail = c.execute("SELECT * FROM leads WHERE email = ?", (email,)).fetchone() if email else None
            existente = por_tel or por_mail
            if not existente:
                cur = c.execute(
                    """INSERT INTO leads (telefono, email, nombre, fuente, fuente_detalle, mensaje_inicial, consentimiento,
                       estado, datos, creado, actualizado) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (telefono, email, datos.get("nombre", ""), datos["fuente"], datos.get("fuente_detalle", ""),
                     datos.get("mensaje", ""), int(bool(datos.get("consentimiento"))),
                     "nuevo" if telefono else "sin_whatsapp", json.dumps(datos.get("datos") or {}, ensure_ascii=False),
                     momento, momento))
                lead = c.execute("SELECT * FROM leads WHERE id = ?", (cur.lastrowid,)).fetchone()
                return Alta(dict(lead), True)
            aviso = ""
            cambios: dict = {}
            if por_tel and por_mail and por_tel["id"] != por_mail["id"]:
                aviso = (f"El email {email} ya es del lead {por_mail['id']} y el teléfono del lead {por_tel['id']}: "
                         "se completó el del teléfono; revisar si son la misma persona")
            if telefono and not existente["telefono"]:
                cambios["telefono"] = telefono
                if existente["estado"] == "sin_whatsapp":
                    cambios["estado"] = "nuevo"
            if email and not existente["email"] and not por_mail:
                cambios["email"] = email
            if datos.get("nombre") and not existente["nombre"]:
                cambios["nombre"] = datos["nombre"]
            if datos.get("mensaje") and not existente["mensaje_inicial"]:
                cambios["mensaje_inicial"] = datos["mensaje"]
            if datos.get("consentimiento"):
                cambios["consentimiento"] = 1
            previos = json.loads(existente["datos"] or "{}")
            nuevos = {k: v for k, v in (datos.get("datos") or {}).items() if v not in (None, "") and not previos.get(k)}
            if nuevos:
                cambios["datos"] = json.dumps({**previos, **nuevos}, ensure_ascii=False)
            sets = ", ".join(f"{k} = ?" for k in cambios)
            c.execute(f"UPDATE leads SET {sets + ', ' if sets else ''}veces_recibido = veces_recibido + 1, "
                      "actualizado = ? WHERE id = ?", (*cambios.values(), momento, existente["id"]))
            lead = c.execute("SELECT * FROM leads WHERE id = ?", (existente["id"],)).fetchone()
            return Alta(dict(lead), False, aviso)

    def lead(self, lead_id: int) -> dict | None:
        with self._conexion() as c:
            fila = c.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
            return dict(fila) if fila else None

    def lead_por_telefono(self, telefono: str) -> dict | None:
        with self._conexion() as c:
            fila = c.execute("SELECT * FROM leads WHERE telefono = ?", (telefono,)).fetchone()
            return dict(fila) if fila else None

    def actualizar(self, lead_id: int, ahora: datetime, **campos) -> dict:
        """Actualiza columnas por lista blanca (nunca nombres que vengan de afuera)."""
        permitidas = {"estado", "datos", "puntaje", "temperatura", "motivo", "mensajes_lead", "seguimientos", "intentos_envio",
                      "ultimo_mensaje_lead", "ultimo_contacto", "contactado_en", "bot_pausado", "vendedor_avisado", "crm_id",
                      "crm_estado", "nombre"}
        desconocidas = set(campos) - permitidas
        if desconocidas:
            raise ValueError(f"Columnas no permitidas: {desconocidas}")
        if "estado" in campos and campos["estado"] not in ESTADOS:
            raise ValueError(f"Estado inválido: {campos['estado']}")
        if "datos" in campos and isinstance(campos["datos"], dict):
            campos["datos"] = json.dumps(campos["datos"], ensure_ascii=False)
        sets = ", ".join(f"{k} = ?" for k in campos)
        with self._transaccion() as c:
            c.execute(f"UPDATE leads SET {sets + ', ' if sets else ''}actualizado = ? WHERE id = ?",
                      (*campos.values(), a_texto(ahora), lead_id))
            fila = c.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if not fila:
            raise KeyError(f"No existe el lead {lead_id}")
        return dict(fila)

    def sumar_mensaje_lead(self, lead_id: int, ahora: datetime) -> dict:
        with self._transaccion() as c:
            c.execute("UPDATE leads SET mensajes_lead = mensajes_lead + 1, ultimo_mensaje_lead = ?, actualizado = ? "
                      "WHERE id = ?", (a_texto(ahora), a_texto(ahora), lead_id))
            return dict(c.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone())

    def marcar_seguimiento(self, lead_id: int, numero_esperado: int, ahora: datetime) -> bool:
        """Reserva el seguimiento N de forma atómica: si otro proceso ya lo tomó, devuelve False (sin duplicados)."""
        with self._transaccion() as c:
            cur = c.execute("UPDATE leads SET seguimientos = seguimientos + 1, ultimo_contacto = ?, actualizado = ? "
                            "WHERE id = ? AND seguimientos = ?", (a_texto(ahora), a_texto(ahora), lead_id, numero_esperado))
            return cur.rowcount == 1

    def marcar_vendedor_avisado(self, lead_id: int, ahora: datetime) -> bool:
        """True solo la primera vez (el vendedor recibe un único aviso por lead)."""
        with self._transaccion() as c:
            cur = c.execute("UPDATE leads SET vendedor_avisado = ? WHERE id = ? AND vendedor_avisado IS NULL",
                            (a_texto(ahora), lead_id))
            return cur.rowcount == 1

    def desmarcar_vendedor_avisado(self, lead_id: int) -> None:
        with self._transaccion() as c:
            c.execute("UPDATE leads SET vendedor_avisado = NULL WHERE id = ?", (lead_id,))

    def leads_para_seguimiento(self, limite: int = 200) -> list[dict]:
        with self._conexion() as c:
            filas = c.execute("SELECT * FROM leads WHERE estado IN ('contactado', 'calificando') AND bot_pausado = 0 "
                              "AND telefono IS NOT NULL ORDER BY id LIMIT ?", (limite,)).fetchall()
            return [dict(f) for f in filas]

    def leads_sin_contactar(self, limite: int = 100) -> list[dict]:
        with self._conexion() as c:
            filas = c.execute("SELECT * FROM leads WHERE estado IN ('nuevo', 'error_envio') AND bot_pausado = 0 "
                              "AND telefono IS NOT NULL ORDER BY id LIMIT ?", (limite,)).fetchall()
            return [dict(f) for f in filas]

    def calientes_sin_aviso(self, limite: int = 50) -> list[dict]:
        with self._conexion() as c:
            # Calientes ya calificados y los que pidieron una persona (si el aviso falló, se reintenta).
            filas = c.execute("SELECT * FROM leads WHERE ((temperatura = 'caliente' AND estado = 'calificado') "
                              "OR estado = 'derivado') AND vendedor_avisado IS NULL ORDER BY id LIMIT ?",
                              (limite,)).fetchall()
            return [dict(f) for f in filas]

    def listar(self, estado: str | None = None, temperatura: str | None = None, buscar: str | None = None,
               orden: str = "id", desde_id: int | None = None, limite: int = 50) -> list[dict]:
        """Lista con filtros, orden por lista blanca y paginación por cursor (id descendente)."""
        columna = COLUMNAS_ORDEN.get(orden, "id")
        condiciones, params = [], []
        if estado:
            condiciones.append("estado = ?")
            params.append(estado)
        if temperatura:
            condiciones.append("temperatura = ?")
            params.append(temperatura)
        if buscar:
            condiciones.append("(nombre LIKE ? ESCAPE '\\' OR telefono LIKE ? ESCAPE '\\' OR email LIKE ? ESCAPE '\\')")
            patron = "%" + buscar.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            params += [patron] * 3
        if desde_id:
            condiciones.append("id < ?")
            params.append(desde_id)
        where = ("WHERE " + " AND ".join(condiciones)) if condiciones else ""
        limite = max(1, min(int(limite), MAX_POR_PAGINA))
        orden_sql = "id DESC" if columna == "id" else f"{columna} DESC, id DESC"
        with self._conexion() as c:
            filas = c.execute(f"SELECT * FROM leads {where} ORDER BY {orden_sql} LIMIT ?", (*params, limite)).fetchall()
            return [dict(f) for f in filas]

    def contar_por(self) -> dict:
        with self._conexion() as c:
            estados = {f[0]: f[1] for f in c.execute("SELECT estado, COUNT(*) FROM leads GROUP BY estado")}
            temps = {f[0] or "sin_calificar": f[1] for f in c.execute("SELECT temperatura, COUNT(*) FROM leads GROUP BY temperatura")}
            return {"total": sum(estados.values()), "por_estado": estados, "por_temperatura": temps}

    # ------------------------------------------------------------------ mensajes
    def guardar_mensaje(self, lead_id: int, direccion: str, texto: str, ahora: datetime, wamid: str | None = None) -> bool:
        """False si ese wamid ya estaba (Meta reintentó el aviso)."""
        with self._transaccion() as c:
            cur = c.execute("INSERT OR IGNORE INTO mensajes (lead_id, direccion, texto, wamid, fecha) VALUES (?, ?, ?, ?, ?)",
                            (lead_id, direccion, texto[:4096], wamid, a_texto(ahora)))
            return cur.rowcount == 1

    def lead_de_mensaje(self, wamid: str) -> dict | None:
        """El lead al que se le mandó ese mensaje (para leer los estados 'failed' que avisa Meta)."""
        with self._conexion() as c:
            fila = c.execute("SELECT l.* FROM mensajes m JOIN leads l ON l.id = m.lead_id "
                             "WHERE m.wamid = ? AND m.direccion = 'saliente'", (wamid,)).fetchone()
            return dict(fila) if fila else None

    def mensajes(self, lead_id: int, ultimos: int = 30) -> list[dict]:
        with self._conexion() as c:
            filas = c.execute("SELECT * FROM (SELECT * FROM mensajes WHERE lead_id = ? ORDER BY id DESC LIMIT ?) "
                              "ORDER BY id", (lead_id, ultimos)).fetchall()
            return [dict(f) for f in filas]

    def mensajes_entrantes_desde(self, lead_id: int, desde: datetime) -> int:
        with self._conexion() as c:
            return c.execute("SELECT COUNT(*) FROM mensajes WHERE lead_id = ? AND direccion = 'entrante' AND fecha >= ?",
                             (lead_id, a_texto(desde))).fetchone()[0]

    # ------------------------------------------------------------------ cola del CRM
    def encolar_crm(self, lead_id: int, ahora: datetime) -> None:
        with self._transaccion() as c:
            c.execute("INSERT INTO crm_cola (lead_id, intentos, proximo) VALUES (?, 0, ?) "
                      "ON CONFLICT(lead_id) DO UPDATE SET proximo = excluded.proximo, intentos = 0",
                      (lead_id, a_texto(ahora)))
            c.execute("UPDATE leads SET crm_estado = 'pendiente' WHERE id = ?", (lead_id,))

    def crm_pendientes(self, ahora: datetime, limite: int = 50) -> list[dict]:
        with self._conexion() as c:
            filas = c.execute("SELECT * FROM crm_cola WHERE proximo <= ? ORDER BY proximo, lead_id LIMIT ?",
                              (a_texto(ahora), limite)).fetchall()
            return [dict(f) for f in filas]

    def crm_listo(self, lead_id: int, crm_id: str | None, ahora: datetime, proximo_visto: str) -> None:
        """Sale de la cola solo si nadie lo volvió a encolar mientras se enviaba (si no, se pierde el cambio nuevo)."""
        with self._transaccion() as c:
            c.execute("DELETE FROM crm_cola WHERE lead_id = ? AND proximo = ?", (lead_id, proximo_visto))
            c.execute("UPDATE leads SET crm_id = COALESCE(?, crm_id), crm_estado = 'ok', actualizado = ? WHERE id = ?",
                      (crm_id, a_texto(ahora), lead_id))

    def crm_fallo(self, lead_id: int, error: str, ahora: datetime, max_intentos: int) -> int:
        with self._transaccion() as c:
            fila = c.execute("SELECT intentos FROM crm_cola WHERE lead_id = ?", (lead_id,)).fetchone()
            intentos = (fila[0] if fila else 0) + 1
            if intentos >= max_intentos:
                c.execute("DELETE FROM crm_cola WHERE lead_id = ?", (lead_id,))
                c.execute("UPDATE leads SET crm_estado = 'error' WHERE id = ?", (lead_id,))
            else:
                espera = timedelta(minutes=min(2 ** intentos, 360))
                c.execute("UPDATE crm_cola SET intentos = ?, proximo = ?, ultimo_error = ? WHERE lead_id = ?",
                          (intentos, a_texto(ahora + espera), error[:500], lead_id))
            return intentos
