"""Infraestructura de squads.json para "Quem é?": sanity check por club, merge con la versión
anterior, escritura atómica y SPARQL a Wikidata (para completar datos de los jugadores).
La fuente del plantel (pt.wikipedia, "Elenco atual") está en torcedor/ptwiki.py.
"""

import datetime
import json
import logging
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

logger = logging.getLogger('torcedor')

SPARQL_URL = 'https://query.wikidata.org/sparql'
MIN_PLAYERS = 18
MAX_PLAYERS = 45
MAX_DROP = 0.30


def run_sparql(query, user_agent, retries=2, timeout=90):
    body = urllib.parse.urlencode({'query': query, 'format': 'json'}).encode()
    last_exc = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(SPARQL_URL, data=body, headers={
            'User-Agent': user_agent,
            'Accept': 'application/sparql-results+json',
            'Content-Type': 'application/x-www-form-urlencoded',
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)['results']['bindings']
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            last_exc = exc
            retry_after = getattr(exc, 'headers', None) and exc.headers.get('Retry-After')
            time.sleep(int(retry_after) if retry_after and retry_after.isdigit() else 5 * (attempt + 1))
    raise last_exc


def check_club(count, prev_count, min_players=MIN_PLAYERS, max_players=MAX_PLAYERS, max_drop=MAX_DROP):
    """Sanity check de un club. Devuelve (ok, motivo)."""
    if count < min_players:
        return False, f'{count} jugadores < {min_players}'
    if count > max_players:
        return False, f'{count} jugadores > {max_players}'
    if prev_count and count < prev_count * (1 - max_drop):
        return False, f'caída de {prev_count} a {count} (>{int(max_drop * 100)}%)'
    return True, 'ok'


def merge_squads(clubs, fetched, previous, now_iso):
    """Arma el squads.json nuevo.

    clubs: lista de clubes de la config; fetched: {slug: lista de jugadores, o dict con 'players'
    y metadatos (source, source_updated) que se copian al club, o Exception};
    previous: squads.json anterior (dict) o None. Un club que falla (error o sanity check)
    conserva sus datos previos. Devuelve (documento, reporte por club)."""
    prev_clubs = (previous or {}).get('clubs', {})
    out, report = {}, []
    for club in clubs:
        slug = club['slug']
        prev = prev_clubs.get(slug)
        prev_count = len(prev['players']) if prev else 0
        result = fetched.get(slug)
        meta = {}
        if isinstance(result, dict):  # {'players': [...], 'source': ..., 'source_updated': ...}
            meta = {k: v for k, v in result.items() if k != 'players'}
            result = result['players']
        if isinstance(result, Exception) or result is None:
            ok, reason, count = False, f'error: {result}' if result is not None else 'sin datos', None
        else:
            count = len(result)
            ok, reason = check_club(count, prev_count)
        if ok:
            out[slug] = {'name': club['name'], 'qid': club['qid'], 'updated_at': now_iso, **meta, 'players': result}
            status = 'OK'
        elif prev:
            out[slug] = prev
            status = 'KEPT'
        else:
            status = 'MISSING'
        report.append({
            'slug': slug, 'status': status, 'reason': reason, 'count': count, 'prev': prev_count,
            'players': result if isinstance(result, list) else [], **meta,
        })
    doc = {'schema': 2, 'source': 'pt.wikipedia + wikidata', 'generated_at': now_iso, 'clubs': out}
    return doc, report


def read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except ValueError:
        logger.warning('squads.json previo ilegible en %s, se ignora', path)
        return None


def write_atomic(path, data):
    """Escribe JSON en un temporal del mismo directorio y lo renombra encima (atómico)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.squads-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)  # nginx (www-data) tiene que poder leerlo
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def coverage(players, field):
    if not players:
        return 0
    return round(100 * sum(1 for p in players if p.get(field)) / len(players))


def median_age(players, today):
    ages = sorted(
        (today - datetime.date.fromisoformat(p['birth_date'])).days / 365.25
        for p in players if p.get('birth_date')
    )
    if not ages:
        return None
    mid = len(ages) // 2
    return round(ages[mid] if len(ages) % 2 else (ages[mid - 1] + ages[mid]) / 2, 1)
