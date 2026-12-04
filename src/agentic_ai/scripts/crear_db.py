"""Fase A: generación de datos de ejemplo y carga en SQLite.

Uso (desde la raíz del proyecto):
    python scripts/crear_db.py
    python scripts/crear_db.py --filas 800 --semilla 7

Genera:
    data/ventas.csv  -> datos sintéticos de ventas
    data/ventas.db   -> base SQLite con la tabla `ventas`
"""

import argparse
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

RAIZ = Path(__file__).resolve().parent.parent
DIR_DATOS = RAIZ / "data"
RUTA_CSV = DIR_DATOS / "ventas.csv"
RUTA_DB = DIR_DATOS / "ventas.db"

# Cada sede tiene su propio equipo de vendedores.
VENDEDORES_POR_SEDE: dict[str, list[str]] = {
    "Bogotá": ["Laura Gómez", "Andrés Rojas", "Camila Torres", "Felipe Ortiz"],
    "Medellín": ["Juliana Restrepo", "Santiago Cardona", "Valentina Ríos"],
    "Cali": ["Daniela Mejía", "Sebastián Valencia", "Paola Ocampo"],
    "Barranquilla": ["Carlos Pérez", "Mariana Vargas"],
    "Bucaramanga": ["Ricardo Duarte", "Natalia Ardila"],
}

# Producto -> precio base en COP.
PRODUCTOS: dict[str, int] = {
    "Portátil": 3_200_000,
    "Monitor 24\"": 780_000,
    "Teclado mecánico": 260_000,
    "Mouse inalámbrico": 85_000,
    "Auriculares": 190_000,
    "Impresora": 650_000,
    "Tablet": 1_450_000,
    "Smartphone": 2_300_000,
    "Webcam HD": 140_000,
    "Disco duro externo": 320_000,
}

# Pesos: las sedes grandes venden más y los productos baratos rotan más.
PESO_SEDES = {"Bogotá": 35, "Medellín": 25, "Cali": 20, "Barranquilla": 12, "Bucaramanga": 8}


def generar_ventas(n_filas: int, semilla: int) -> pd.DataFrame:
    """Crea un DataFrame sintético con las columnas del enunciado."""
    rng = random.Random(semilla)
    inicio, fin = date(2025, 1, 1), date(2026, 11, 30)
    dias = (fin - inicio).days

    sedes = list(PESO_SEDES)
    pesos_sede = list(PESO_SEDES.values())
    productos = list(PRODUCTOS)
    pesos_prod = [1 / (PRODUCTOS[p] ** 0.5) for p in productos]

    filas = []
    for i in range(1, n_filas + 1):
        sede = rng.choices(sedes, weights=pesos_sede)[0]
        producto = rng.choices(productos, weights=pesos_prod)[0]
        precio_base = PRODUCTOS[producto]
        # Variación de ±8 % redondeada a miles de pesos.
        precio = round(precio_base * rng.uniform(0.92, 1.08), -3)
        filas.append(
            {
                "id": i,
                "vendedor": rng.choice(VENDEDORES_POR_SEDE[sede]),
                "sede": sede,
                "producto": producto,
                "cantidad": rng.randint(1, 10 if precio_base < 500_000 else 4),
                "precio": int(precio),
                "fecha": (inicio + timedelta(days=rng.randint(0, dias))).isoformat(),
            }
        )
    return pd.DataFrame(filas).sort_values("fecha").reset_index(drop=True)


def cargar_en_sqlite(df: pd.DataFrame, ruta_db: Path) -> None:
    """Recrea la tabla `ventas` con esquema explícito e índices."""
    if ruta_db.exists():
        ruta_db.unlink()
    with sqlite3.connect(ruta_db) as con:
        con.execute(
            """
            CREATE TABLE ventas (
                id       INTEGER PRIMARY KEY,
                vendedor TEXT    NOT NULL,
                sede     TEXT    NOT NULL,
                producto TEXT    NOT NULL,
                cantidad INTEGER NOT NULL CHECK (cantidad > 0),
                precio   REAL    NOT NULL CHECK (precio >= 0),
                fecha    TEXT    NOT NULL  -- formato ISO: YYYY-MM-DD
            )
            """
        )
        df.to_sql("ventas", con, if_exists="append", index=False)
        con.execute("CREATE INDEX idx_ventas_sede ON ventas(sede)")
        con.execute("CREATE INDEX idx_ventas_fecha ON ventas(fecha)")


def verificar(ruta_db: Path) -> None:
    """Imprime comprobaciones básicas sobre la base creada."""
    with sqlite3.connect(ruta_db) as con:
        total = con.execute("SELECT COUNT(*) FROM ventas").fetchone()[0]
        print(f"Filas cargadas: {total}")
        print("\nVentas por sede (valor total):")
        for sede, valor in con.execute(
            "SELECT sede, SUM(cantidad*precio) FROM ventas GROUP BY sede ORDER BY 2 DESC"
        ):
            print(f"  {sede:<13} ${valor:>15,.0f}")
        print("\nTop 5 productos en Medellín (unidades):")
        for prod, uds in con.execute(
            "SELECT producto, SUM(cantidad) FROM ventas WHERE sede='Medellín' "
            "GROUP BY producto ORDER BY 2 DESC LIMIT 5"
        ):
            print(f"  {prod:<20} {uds}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Genera datos de ventas y la BD SQLite.")
    parser.add_argument("--filas", type=int, default=400, help="Número de ventas (def. 400)")
    parser.add_argument("--semilla", type=int, default=42, help="Semilla aleatoria (def. 42)")
    args = parser.parse_args()

    DIR_DATOS.mkdir(exist_ok=True)
    df = generar_ventas(args.filas, args.semilla)
    df.to_csv(RUTA_CSV, index=False, encoding="utf-8")
    cargar_en_sqlite(df, RUTA_DB)

    print(f"CSV: {RUTA_CSV}\nBD:  {RUTA_DB}\n")
    verificar(RUTA_DB)


if __name__ == "__main__":
    main()
