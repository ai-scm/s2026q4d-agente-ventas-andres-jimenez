"""Fase B: servidor MCP de solo lectura sobre la base SQLite de ventas.

Expone dos herramientas al agente:
    - obtener_esquema(): tablas, columnas, valores de ejemplo y notas de dialecto.
    - ejecutar_consulta(sql): ejecuta un SELECT validado y devuelve filas en JSON.

Se ejecuta como proceso independiente con transporte stdio, el agente lo lanza solo:
    python mcp_server/sql_server.py

IMPORTANTE: con stdio, stdout es el canal del protocolo. Nunca uses print();
para depurar escribe en stderr (logging).

Seguridad en capas (la 1 es la que realmente protege; las demás ayudan al LLM):
    1. La BD se abre en modo solo lectura (mode=ro + PRAGMA query_only).
    2. Solo se permite UNA sentencia que empiece por SELECT o WITH.
    3. Se bloquean palabras clave de escritura/administración.
    4. Se limita el número de filas y el tiempo de ejecución.
"""

import logging
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="[sql_server] %(message)s")
log = logging.getLogger("sql_server")

# --- Configuración ----------------------------------------------------------
RAIZ = Path(__file__).resolve().parent.parent
RUTA_DB = Path(os.environ.get("VENTAS_DB", RAIZ / "data" / "ventas.db"))
MAX_FILAS = int(os.environ.get("VENTAS_MAX_FILAS", 1000))
TIMEOUT_SEGUNDOS = float(os.environ.get("VENTAS_TIMEOUT", 5))
MUESTRA_VALORES = 12  # máx. de valores distintos mostrados por columna de texto

PALABRAS_PROHIBIDAS = {
    "INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "REPLACE",
    "ATTACH", "DETACH", "PRAGMA", "VACUUM", "TRUNCATE", "REINDEX", "SAVEPOINT",
    "BEGIN", "COMMIT", "ROLLBACK",
}

mcp = FastMCP("ventas-sql")


# --- Utilidades -------------------------------------------------------------
class ConsultaInvalida(ValueError):
    """La consulta no cumple las reglas de seguridad."""


def _conectar() -> sqlite3.Connection:
    """Abre la BD en modo solo lectura."""
    if not RUTA_DB.exists():
        raise FileNotFoundError(
            f"No existe la base de datos en {RUTA_DB}. Ejecuta scripts/crear_db.py primero."
        )
    con = sqlite3.connect(f"file:{RUTA_DB.as_posix()}?mode=ro", uri=True)
    con.execute("PRAGMA query_only = ON")
    return con


def _limpiar_sql(sql: str) -> str:
    """Quita comentarios y literales de texto para poder inspeccionar la sentencia."""
    sin_comentarios = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", "''", sin_comentarios)


def validar_sql(sql: str) -> str:
    """Valida que `sql` sea una única consulta de lectura. Devuelve el SQL normalizado."""
    if not sql or not sql.strip():
        raise ConsultaInvalida("La consulta está vacía.")

    sql = sql.strip().rstrip(";").strip()
    inspeccion = _limpiar_sql(sql)

    if ";" in inspeccion:
        raise ConsultaInvalida("Solo se permite una sentencia por consulta.")
    if not re.match(r"^\s*(SELECT|WITH)\b", inspeccion, flags=re.IGNORECASE):
        raise ConsultaInvalida("Solo se permiten consultas que empiecen por SELECT o WITH.")

    palabras = set(re.findall(r"[A-Za-z_]+", inspeccion.upper()))
    encontradas = sorted(palabras & PALABRAS_PROHIBIDAS)
    if encontradas:
        raise ConsultaInvalida(f"Palabras no permitidas: {', '.join(encontradas)}.")
    return sql


# --- Herramientas MCP -------------------------------------------------------
@mcp.tool()
def obtener_esquema() -> dict[str, Any]:
    """Describe la base de datos de ventas: tablas, columnas, valores de ejemplo y rangos.

    Llámala ANTES de escribir SQL para usar nombres exactos de columnas y valores
    (por ejemplo sedes con tilde como 'Bogotá' o 'Medellín').
    """
    with _conectar() as con:
        tablas = [
            r[0]
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        esquema: dict[str, Any] = {}
        for tabla in tablas:
            columnas = []
            for _, nombre, tipo, *_ in con.execute(f'PRAGMA table_info("{tabla}")'):
                info: dict[str, Any] = {"nombre": nombre, "tipo": tipo}
                if tipo.upper() == "TEXT" and nombre != "fecha":
                    valores = [
                        r[0]
                        for r in con.execute(
                            f'SELECT DISTINCT "{nombre}" FROM "{tabla}" ORDER BY 1 LIMIT ?',
                            (MUESTRA_VALORES + 1,),
                        )
                    ]
                    info["valores_ejemplo"] = valores[:MUESTRA_VALORES]
                    info["hay_mas_valores"] = len(valores) > MUESTRA_VALORES
                elif tipo.upper() in ("INTEGER", "REAL"):
                    minimo, maximo = con.execute(
                        f'SELECT MIN("{nombre}"), MAX("{nombre}") FROM "{tabla}"'
                    ).fetchone()
                    info["rango"] = [minimo, maximo]
                columnas.append(info)
            filas = con.execute(f'SELECT COUNT(*) FROM "{tabla}"').fetchone()[0]
            esquema[tabla] = {"filas": filas, "columnas": columnas}

        if "ventas" in esquema:
            desde, hasta = con.execute("SELECT MIN(fecha), MAX(fecha) FROM ventas").fetchone()
            esquema["ventas"]["rango_fechas"] = [desde, hasta]

    return {
        "dialecto": "SQLite",
        "tablas": esquema,
        "notas": [
            "El valor de una venta es cantidad * precio (precio en COP, es unitario).",
            "'Más vendido' puede ser por unidades (SUM(cantidad)) o por valor (SUM(cantidad*precio)); "
            "si la pregunta es ambigua, indica en la respuesta qué criterio usaste.",
            "fecha es TEXT en formato ISO YYYY-MM-DD: usa strftime('%Y-%m', fecha) para agrupar por mes.",
            "Respeta tildes y mayúsculas en los valores (p. ej. 'Medellín').",
            f"Las consultas devuelven como máximo {MAX_FILAS} filas.",
        ],
    }


@mcp.tool()
def ejecutar_consulta(sql: str) -> dict[str, Any]:
    """Ejecuta una consulta SELECT (solo lectura) sobre la base de ventas.

    Args:
        sql: una única sentencia SQLite que empiece por SELECT o WITH.

    Returns:
        {"ok": True, "columnas": [...], "filas": [[...]], "total_filas": n, "truncado": bool}
        o {"ok": False, "error": "..."} para que puedas corregir la consulta y reintentar.
    """
    try:
        sql = validar_sql(sql)
    except ConsultaInvalida as exc:
        log.info("Consulta rechazada: %s", exc)
        return {"ok": False, "error": str(exc)}

    limite_tiempo = time.monotonic() + TIMEOUT_SEGUNDOS
    try:
        with _conectar() as con:
            # Cancela la consulta si excede el tiempo (se invoca cada 10.000 instrucciones VM).
            con.set_progress_handler(lambda: time.monotonic() > limite_tiempo, 10_000)
            cursor = con.execute(sql)
            columnas = [d[0] for d in cursor.description or []]
            filas = cursor.fetchmany(MAX_FILAS + 1)
    except sqlite3.OperationalError as exc:
        mensaje = "La consulta superó el tiempo máximo." if "interrupted" in str(exc) else str(exc)
        log.info("Error SQL: %s", mensaje)
        return {"ok": False, "error": mensaje}
    except sqlite3.Error as exc:
        log.info("Error SQL: %s", exc)
        return {"ok": False, "error": str(exc)}

    truncado = len(filas) > MAX_FILAS
    filas = [list(f) for f in filas[:MAX_FILAS]]
    log.info("OK: %d filas%s", len(filas), " (truncado)" if truncado else "")
    return {
        "ok": True,
        "columnas": columnas,
        "filas": filas,
        "total_filas": len(filas),
        "truncado": truncado,
    }


if __name__ == "__main__":
    log.info("Iniciando servidor MCP. BD: %s", RUTA_DB)
    mcp.run(transport="stdio")
