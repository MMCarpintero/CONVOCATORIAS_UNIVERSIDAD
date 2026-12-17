#!/usr/bin/env python3
"""Sistema de monitorización de convocatorias de plazas universitarias.

Flujo general (ver README.md para más detalle):
  1. Carga la configuración (config/config.yaml) y las palabras clave
     (config/keywords.yaml).
  2. Para cada universidad activa, descarga y parsea sus convocatorias
     mediante el scraper correspondiente en universidades/.
  3. Filtra las convocatorias cuyo título o área contengan alguna
     palabra clave.
  4. Descarta las que ya están cerradas (fecha límite pasada) o que ya
     se notificaron anteriormente (registradas en SQLite).
  5. Envía un correo electrónico por cada convocatoria nueva y la
     marca como notificada.

Si una universidad falla (error de red, cambio de estructura HTML,
etc.), se registra el error y se continúa con el resto: un fallo
puntual nunca debe detener la ejecución completa.
"""

from __future__ import annotations

import argparse
import importlib
import logging
import os
import re
import sys
import time
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import yaml

# Permite ejecutar "python main.py" desde cualquier directorio.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from database.db import BaseDatos  # noqa: E402
from universidades.base import Convocatoria, ScraperUniversidad  # noqa: E402
from utils.date_utils import convocatoria_cerrada, dias_restantes  # noqa: E402
from utils.email_sender import (  # noqa: E402
    CredencialesSMTP,
    ErrorEnvioCorreo,
    construir_cuerpo_html,
    enviar_correo,
)
from utils.logger import configurar_logger  # noqa: E402
from utils.pdf_utils import descargar_texto_pdf  # noqa: E402

RUTA_BASE = Path(__file__).resolve().parent


def cargar_yaml(ruta: Path) -> Dict[str, Any]:
    with open(ruta, "r", encoding="utf-8") as archivo:
        return yaml.safe_load(archivo)


def normalizar_texto(texto: Optional[str]) -> str:
    """Minúsculas, sin tildes y con los espacios colapsados."""
    if not texto:
        return ""
    sin_tildes = "".join(
        c for c in unicodedata.normalize("NFD", texto) if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"\s+", " ", sin_tildes.lower()).strip()


Regla = Union[str, Sequence[str]]


def _posicion(termino: str, texto_norm: str) -> int:
    """Posición del término al inicio de una palabra (o -1)."""
    coincidencia = re.search(r"(?<!\w)" + re.escape(normalizar_texto(termino)), texto_norm)
    return coincidencia.start() if coincidencia else -1


def buscar_coincidencia(texto_norm: str, reglas: Sequence[Regla]) -> Optional[str]:
    """Devuelve la primera regla que se cumple, con un fragmento del texto.

    Una regla es un texto o una lista de textos que deben aparecer todos.
    """
    for regla in reglas:
        terminos = [regla] if isinstance(regla, str) else list(regla)
        posiciones = [_posicion(t, texto_norm) for t in terminos]
        if all(p >= 0 for p in posiciones):
            inicio = max(0, posiciones[0] - 70)
            fragmento = texto_norm[inicio : posiciones[0] + 110]
            return f"{' + '.join(terminos)}: «…{fragmento}…»"
    return None


def esta_cerrada_por_titulo(titulo: str, palabras_cerradas: Sequence[str]) -> bool:
    titulo_norm = normalizar_texto(titulo)
    return any(_posicion(p, titulo_norm) >= 0 for p in palabras_cerradas)


def analizar_documentos(
    scraper: ScraperUniversidad,
    convocatoria: Convocatoria,
    reglas_documento: Sequence[Regla],
    max_documentos: int,
    logger: logging.Logger,
) -> Tuple[Optional[str], bool]:
    """Lee los PDF del anuncio y busca las reglas en su texto.

    Returns:
        (coincidencia o None, análisis_completo). Si algún documento no se
        pudo leer, el análisis es incompleto y el anuncio se reintentará.
    """
    completo = True
    for url in convocatoria.documentos[:max_documentos]:
        texto = descargar_texto_pdf(url, scraper.timeout, scraper.headers)
        if texto is None:
            completo = False
            continue
        coincidencia = buscar_coincidencia(normalizar_texto(texto), reglas_documento)
        if coincidencia:
            logger.info("[%s] Coincidencia en documento %s", scraper.id_universidad, url)
            return coincidencia, True
    return None, completo


def instanciar_scraper(config_universidad: Dict[str, Any], comportamiento: Dict[str, Any]) -> ScraperUniversidad:
    """Importa dinámicamente el módulo/clase indicados en config.yaml y
    devuelve una instancia lista para usar."""
    modulo = importlib.import_module(f"universidades.{config_universidad['modulo']}")
    clase = getattr(modulo, config_universidad["clase"])
    return clase(
        url=config_universidad["url"],
        timeout=comportamiento["timeout_segundos"],
        user_agent=comportamiento["user_agent"],
    )


def obtener_convocatorias_con_reintentos(
    scraper: ScraperUniversidad,
    reintentos: int,
    espera_segundos: float,
    logger: logging.Logger,
) -> List[Convocatoria]:
    ultimo_error: Optional[Exception] = None
    for intento in range(1, reintentos + 1):
        try:
            return scraper.obtener_convocatorias()
        except Exception as error:  # noqa: BLE001 - un fallo aquí nunca debe tumbar el sistema
            ultimo_error = error
            logger.warning(
                "[%s] Intento %d/%d fallido: %s",
                scraper.id_universidad,
                intento,
                reintentos,
                error,
            )
            if intento < reintentos:
                time.sleep(espera_segundos)

    logger.error("[%s] No se pudo obtener información tras %d intentos: %s", scraper.id_universidad, reintentos, ultimo_error)
    return []


def obtener_credenciales_smtp(config: Dict[str, Any]) -> CredencialesSMTP:
    """Lee las credenciales SMTP desde variables de entorno (secretos de
    GitHub Actions). Lanza un error claro si falta alguna."""
    variables_requeridas = ["SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_DESTINO"]
    faltantes = [variable for variable in variables_requeridas if not os.environ.get(variable)]
    if faltantes:
        raise RuntimeError(
            "Faltan variables de entorno necesarias para el envío de correo: "
            + ", ".join(faltantes)
            + ". Configúralas como 'secrets' en GitHub Actions (ver README.md)."
        )

    return CredencialesSMTP(
        host=os.environ["SMTP_HOST"],
        puerto=int(os.environ["SMTP_PORT"]),
        usuario=os.environ["SMTP_USER"],
        contrasena=os.environ["SMTP_PASSWORD"],
        destino=os.environ["EMAIL_DESTINO"],
        usar_tls=config["correo"].get("usar_tls", True),
    )


def procesar_universidad(
    config_universidad: Dict[str, Any],
    comportamiento: Dict[str, Any],
    reglas: Dict[str, Any],
    base_datos: BaseDatos,
    credenciales_smtp: Optional[CredencialesSMTP],
    asunto_correo: str,
    logger: logging.Logger,
    modo_prueba: bool,
) -> Dict[str, int]:
    """Procesa una universidad de principio a fin y devuelve estadísticas."""
    resumen = {"encontradas": 0, "nuevas": 0, "errores": 0}
    universidad_id = config_universidad["id"]
    max_dias = comportamiento.get("max_antiguedad_dias", 45)
    max_docs = comportamiento.get("max_documentos_por_convocatoria", 4)

    try:
        scraper = instanciar_scraper(config_universidad, comportamiento)
    except Exception as error:  # noqa: BLE001
        logger.error("[%s] Error instanciando el scraper: %s", universidad_id, error)
        resumen["errores"] += 1
        return resumen

    convocatorias = obtener_convocatorias_con_reintentos(
        scraper,
        reintentos=comportamiento["reintentos_por_universidad"],
        espera_segundos=comportamiento["espera_entre_reintentos_segundos"],
        logger=logger,
    )
    resumen["encontradas"] = len(convocatorias)

    for convocatoria in convocatorias:
        try:
            fecha_pub = convocatoria.fecha_publicacion
            if fecha_pub and (date.today() - fecha_pub).days > max_dias:
                continue
            if esta_cerrada_por_titulo(convocatoria.titulo, reglas["cerradas"]):
                continue

            convocatoria_id = BaseDatos.generar_id(
                universidad_id, convocatoria.enlace, convocatoria.titulo
            )
            if base_datos.ya_notificada(convocatoria_id) or base_datos.ya_revisada(convocatoria_id):
                continue

            # 1.º título y área; 2.º, si no hay coincidencia, el texto de los PDF.
            texto_titulo = normalizar_texto(f"{convocatoria.titulo} {convocatoria.area or ''}")
            coincidencia = buscar_coincidencia(texto_titulo, reglas["titulo"])
            analisis_completo = True
            if coincidencia is None and convocatoria.documentos:
                coincidencia, analisis_completo = analizar_documentos(
                    scraper, convocatoria, reglas["documento"], max_docs, logger
                )

            if coincidencia is None:
                if analisis_completo and not modo_prueba:
                    base_datos.marcar_revisada(convocatoria_id)
                continue
            convocatoria.coincidencia = coincidencia

            if convocatoria.cerrada or convocatoria_cerrada(convocatoria.fecha_limite):
                if not modo_prueba:
                    base_datos.marcar_revisada(convocatoria_id)
                continue

            resumen["nuevas"] += 1
            logger.info("[%s] Nueva convocatoria detectada: %s", universidad_id, convocatoria.titulo)
            logger.info("[%s] Motivo: %s", universidad_id, coincidencia)

            if modo_prueba:
                logger.info("[%s] MODO PRUEBA: no se envía correo ni se marca como notificada.", universidad_id)
                continue

            cuerpo_html = construir_cuerpo_html(
                universidad=convocatoria.universidad_nombre,
                titulo=convocatoria.titulo,
                area=convocatoria.area,
                fecha_publicacion=(
                    fecha_pub.strftime("%d/%m/%Y") if fecha_pub else None
                ),
                fecha_limite=(
                    convocatoria.fecha_limite.strftime("%d/%m/%Y") if convocatoria.fecha_limite else None
                ),
                dias_restantes=dias_restantes(convocatoria.fecha_limite),
                enlace=convocatoria.enlace,
                coincidencia=coincidencia,
            )

            assert credenciales_smtp is not None  # ya se validó antes de llamar a esta función
            enviar_correo(credenciales_smtp, asunto_correo, cuerpo_html)
            base_datos.marcar_notificada(convocatoria_id, universidad_id, convocatoria.titulo)

        except ErrorEnvioCorreo as error:
            logger.error("[%s] Error enviando correo: %s", universidad_id, error)
            resumen["errores"] += 1
        except Exception as error:  # noqa: BLE001 - una convocatoria problemática no debe tumbar el resto
            logger.error("[%s] Error procesando una convocatoria: %s", universidad_id, error)
            resumen["errores"] += 1

    return resumen


def main() -> int:
    parser = argparse.ArgumentParser(description="Monitor de convocatorias de plazas universitarias")
    parser.add_argument(
        "--solo",
        help="Ejecuta el sistema solo para el id de una universidad concreta (ej: --solo uva)",
        default=None,
    )
    parser.add_argument(
        "--prueba",
        action="store_true",
        help="Ejecuta el scraping y el filtrado pero NO envía correos ni marca nada como notificado.",
    )
    args = parser.parse_args()

    config = cargar_yaml(RUTA_BASE / "config" / "config.yaml")
    keywords_config = cargar_yaml(RUTA_BASE / config["rutas"]["palabras_clave"])
    reglas = {
        "titulo": keywords_config["palabras_clave"],
        "documento": keywords_config.get("palabras_clave_documento", keywords_config["palabras_clave"]),
        "cerradas": keywords_config.get("palabras_cerradas", []),
    }

    logger = configurar_logger(str(RUTA_BASE / config["rutas"]["log"]))
    logger.info("=== Inicio de ejecución del monitor de convocatorias ===")

    base_datos = BaseDatos(str(RUTA_BASE / config["rutas"]["base_datos"]))

    credenciales_smtp: Optional[CredencialesSMTP] = None
    if not args.prueba:
        try:
            credenciales_smtp = obtener_credenciales_smtp(config)
        except RuntimeError as error:
            logger.error(str(error))
            return 1

    universidades = config["universidades"]
    if args.solo:
        universidades = [u for u in universidades if u["id"] == args.solo]
        if not universidades:
            logger.error("No existe ninguna universidad con id '%s' en config.yaml", args.solo)
            return 1

    resumen_total = {"encontradas": 0, "nuevas": 0, "errores": 0}

    for config_universidad in universidades:
        if not config_universidad.get("activa", True):
            logger.info("[%s] Universidad desactivada en config.yaml, se omite.", config_universidad["id"])
            continue

        logger.info("--- Procesando %s ---", config_universidad["nombre"])
        resumen = procesar_universidad(
            config_universidad=config_universidad,
            comportamiento=config["comportamiento"],
            reglas=reglas,
            base_datos=base_datos,
            credenciales_smtp=credenciales_smtp,
            asunto_correo=config["correo"]["asunto"],
            logger=logger,
            modo_prueba=args.prueba,
        )
        logger.info(
            "[%s] Resumen: %d encontradas, %d nuevas, %d errores.",
            config_universidad["id"],
            resumen["encontradas"],
            resumen["nuevas"],
            resumen["errores"],
        )
        for clave in resumen_total:
            resumen_total[clave] += resumen[clave]

        scraper_pausa = config["comportamiento"]["espera_entre_universidades_segundos"]
        time.sleep(scraper_pausa)

    logger.info(
        "=== Fin de la ejecución. Total: %d encontradas, %d nuevas, %d errores. ===",
        resumen_total["encontradas"],
        resumen_total["nuevas"],
        resumen_total["errores"],
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
