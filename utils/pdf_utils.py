"""Descarga de documentos (PDF) de las convocatorias y extracción de su texto.

Los anuncios de los tablones (p. ej. UVa) publican el centro, el departamento
y el ÁREA solo dentro del PDF adjunto, no en el título. Por eso hay que leer
el documento para saber si una plaza es de Educación Matemática.
"""

from __future__ import annotations

import io
import logging
from typing import Dict, Optional

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

logger = logging.getLogger("monitor_convocatorias")

_MAX_BYTES = 8 * 1024 * 1024
_MAX_PAGINAS = 40


def descargar_texto_pdf(url: str, timeout: int, headers: Dict[str, str]) -> Optional[str]:
    """Descarga un documento y devuelve su texto plano.

    Returns:
        El texto (puede ser cadena vacía si el PDF es una imagen escaneada),
        o None si la descarga o la lectura fallan. Con None el llamador debe
        reintentar en la siguiente ejecución en lugar de dar el anuncio por
        revisado.
    """
    try:
        respuesta = requests.get(url, headers=headers, timeout=timeout)
        respuesta.raise_for_status()
        contenido = respuesta.content
        if len(contenido) > _MAX_BYTES:
            logger.warning("Documento demasiado grande, se omite: %s", url)
            return None

        if contenido.lstrip()[:5] == b"%PDF-":
            lector = PdfReader(io.BytesIO(contenido))
            partes = [pagina.extract_text() or "" for pagina in lector.pages[:_MAX_PAGINAS]]
            texto = "\n".join(partes)
            if not texto.strip():
                logger.warning("PDF sin texto extraíble (¿escaneado?): %s", url)
            return texto

        # Si no es PDF (p. ej. una ficha HTML), se aprovecha su texto visible.
        respuesta.encoding = respuesta.apparent_encoding or respuesta.encoding
        return BeautifulSoup(respuesta.text, "html.parser").get_text(" ", strip=True)
    except Exception as error:  # noqa: BLE001 - un documento roto no debe parar el sistema
        logger.warning("No se pudo leer el documento %s: %s", url, error)
        return None
