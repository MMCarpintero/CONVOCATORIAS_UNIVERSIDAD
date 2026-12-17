"""Scraper del tablón electrónico de anuncios "PDI" de la Universidad de
Valladolid (UVa): https://portal.sede.uva.es/tablon/pdi/1/0/907

La tabla tiene tres columnas: título (con enlace a la ficha), fecha de
publicación y uno o varios PDF. Se revisan las primeras páginas (los anuncios
más recientes van primero) y se guardan los PDF de cada fila, porque el área
(p. ej. «DIDACTICA DE LA MATEMATICA») y el centro suelen constar solo ahí.
"""

from __future__ import annotations

import logging
import re
from typing import List, Optional, Set
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from universidades.base import Convocatoria, ScraperUniversidad
from utils.date_utils import parsear_fecha

logger = logging.getLogger("monitor_convocatorias")

_BASE_URL = "https://portal.sede.uva.es"
#: Páginas del tablón que se revisan en cada ejecución (10 anuncios por página).
_PAGINAS = 3


class ScraperUVa(ScraperUniversidad):
    id_universidad = "uva"
    nombre_universidad = "Universidad de Valladolid (UVa)"

    def _url_pagina(self, numero: int) -> str:
        return re.sub(r"/pdi/\d+/", f"/pdi/{numero}/", self.url, count=1)

    def obtener_convocatorias(self) -> List[Convocatoria]:
        convocatorias: List[Convocatoria] = []
        vistos: Set[str] = set()

        for numero in range(1, _PAGINAS + 1):
            try:
                html = self.descargar_html(self._url_pagina(numero))
            except Exception as error:  # noqa: BLE001
                if numero == 1:
                    raise  # sin la primera página no hay nada que hacer: que reintente main.py
                logger.warning("[UVa] No se pudo leer la página %d del tablón: %s", numero, error)
                break

            for convocatoria in self._parsear_pagina(html):
                if convocatoria.enlace not in vistos:
                    vistos.add(convocatoria.enlace)
                    convocatorias.append(convocatoria)
            self.pausa_cortesia(1)

        logger.info("[UVa] %d anuncios revisados en %d páginas del tablón.", len(convocatorias), _PAGINAS)
        return convocatorias

    def _parsear_pagina(self, html: str) -> List[Convocatoria]:
        soup = BeautifulSoup(html, "html.parser")
        tabla = soup.find("table")
        if tabla is None:
            logger.warning("[UVa] No se encontró ninguna tabla en la página del tablón.")
            return []

        resultado: List[Convocatoria] = []
        for fila in tabla.find_all("tr"):
            celdas = fila.find_all("td")
            if len(celdas) < 2:
                continue
            enlace_tag = celdas[0].find("a")
            if enlace_tag is None:
                continue
            titulo = enlace_tag.get_text(strip=True)
            if not titulo:
                continue

            href = enlace_tag.get("href", "")
            documentos = []
            if len(celdas) > 2:
                documentos = [urljoin(_BASE_URL, a["href"]) for a in celdas[2].find_all("a", href=True)]

            resultado.append(
                Convocatoria(
                    universidad_id=self.id_universidad,
                    universidad_nombre=self.nombre_universidad,
                    titulo=titulo,
                    area=_extraer_area(titulo),
                    fecha_publicacion=parsear_fecha(celdas[1].get_text(strip=True)),
                    fecha_limite=None,
                    enlace=urljoin(_BASE_URL, href) if href else self.url,
                    documentos=documentos,
                )
            )
        return resultado


def _extraer_area(titulo: str) -> Optional[str]:
    """Extrae el área si el título sigue el patrón «Área <nombre>»."""
    coincidencia = re.search(r"[ÁA]rea\s*[:\-]?\s*([^.,]+)", titulo, flags=re.IGNORECASE)
    return coincidencia.group(1).strip() if coincidencia else None
