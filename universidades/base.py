"""Clase base común para todos los scrapers de universidades."""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from typing import List, Optional

import requests

logger = logging.getLogger("monitor_convocatorias")


@dataclass
class Convocatoria:
    """Representa una única convocatoria detectada en la web de origen."""

    universidad_id: str
    universidad_nombre: str
    titulo: str
    area: Optional[str]
    fecha_publicacion: Optional[date]
    fecha_limite: Optional[date]
    enlace: str
    cerrada: bool = False
    #: Enlaces a los PDF adjuntos, donde suelen figurar centro, departamento y área.
    documentos: List[str] = field(default_factory=list)
    #: Motivo por el que se avisa (palabra clave y fragmento de texto).
    coincidencia: Optional[str] = None


class ScraperUniversidad(ABC):
    """Interfaz común que debe implementar cada scraper de universidad."""

    id_universidad: str = "base"
    nombre_universidad: str = "Universidad"

    def __init__(self, url: str, timeout: int, user_agent: str) -> None:
        self.url = url
        self.timeout = timeout
        self.headers = {"User-Agent": user_agent}

    def descargar_html(self, url: Optional[str] = None) -> str:
        """Descarga el HTML de la URL configurada (o de la indicada)."""
        respuesta = requests.get(url or self.url, headers=self.headers, timeout=self.timeout)
        respuesta.raise_for_status()
        respuesta.encoding = respuesta.apparent_encoding or respuesta.encoding
        return respuesta.text

    @abstractmethod
    def obtener_convocatorias(self) -> List[Convocatoria]:
        """Devuelve las convocatorias de la página (lista vacía si no hay)."""
        raise NotImplementedError

    def pausa_cortesia(self, segundos: float) -> None:
        """Pequeña pausa entre peticiones para no saturar el servidor."""
        if segundos > 0:
            time.sleep(segundos)
