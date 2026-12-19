"""Rota dedicada para XHamster."""
from ._adult_site_delivery import build_router

router = build_router("xhamster", "XHamster")
