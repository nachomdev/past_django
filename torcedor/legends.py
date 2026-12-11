"""Leyendas del juego (Time Ideal / Lenda): una lista de 14 niveles por club, cada uno con jugador y
etiqueta. Se editan en el admin de Django (LegendClub con sus LegendLevel); si una app no tiene nada
cargado, se sirve el archivo de torcedor/config como respaldo. La app trae su propia copia por si no
hay red.
"""

import json

from django.conf import settings

from . import timeideal

LEVELS = timeideal.LENDA_LEVEL  # del 1 a la Lenda (nivel secreto)

# Cada app de Android que lee su lista: (archivo de respaldo, etiquetas por defecto).
APPS = {
    'lenda': ('legends.json', [
        'Promessa', 'Reserva', 'Banco', 'Titular', 'Destaque', 'Artilheiro', 'Camisa 10', 'Capitão',
        'Seleção', 'Craque', 'Campeão', 'Ídolo', 'Mito', 'Lenda',
    ]),
    'gimnasia': ('legends_gimnasia.json', [
        'Promesa', 'Reserva', 'Banco', 'Titular', 'Figura', 'La 10', 'Goleador', 'Capitán',
        'Selección', 'Crack', 'Campeón', 'Ídolo', 'Mito', 'Leyenda',
    ]),
}
APP_CHOICES = [('lenda', 'Flamengo - Lenda'), ('gimnasia', 'Gimnasia - Leyenda')]


def fallback_file(app):
    return settings.TORCEDOR['CONFIG_FILE'].parent / APPS[app][0]


def load_file(app):
    with open(fallback_file(app), encoding='utf-8') as f:
        return json.load(f)


def player(lv):
    out = {'name': lv.name}
    if lv.full_name:
        out['full_name'] = lv.full_name
    if lv.cap:
        out['cap'] = True
    return out


def payload(app):
    """Lo que lee la app: {"schema", "clubs": {slug: {"players", ...}}}. Parte del archivo de respaldo y
    cada club cargado en el admin lo reemplaza con sus 14 niveles, nombre y etiquetas ("titles")."""
    from .models import LegendClub

    data = load_file(app)
    out = dict(data.get('clubs', {}))
    for club in LegendClub.objects.filter(app=app).prefetch_related('levels'):
        levels = sorted(club.levels.all(), key=lambda lv: lv.level)
        out[club.slug] = {
            'name': club.name,
            'players': [player(lv) for lv in levels],
            'titles': [lv.title for lv in levels],
        }
    return {**data, 'clubs': out}
