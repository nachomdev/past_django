"""Planteles desde la Wikipedia en portugués ("Elenco atual"), completados con Wikidata.

Cómo se obtiene el plantel de un club:
1. El título del artículo sale del sitelink ptwiki del QID del club (sigue los renombres).
2. Candidatos: la plantilla genérica {{Elenco atual de futebol}} inline en el artículo, las plantillas
   propias del club transcluidas ({{Elenco do Clube X}}, sin femenino/base) y, por si el artículo no
   la transcluye (o la tiene comentada), una búsqueda de plantillas "intitle:Elenco <club>" que solo
   vale si el texto de la plantilla menciona el título del artículo del club (evita Athletic Bilbao
   por Athletico, CD Remo por Clube do Remo). Gana la de tamaño válido, más fresca y más grande.
3. Formatos de jugador soportados:
   - {{Elenco atual de futebol}}: parámetros c<col>_j<n>_num / _pos / _nome (y _nac si existe);
   - filas tipo {{football squad2 player|no=|name=}}, {{Fs player|no=|nat=|pos=|name=}} y similares
     (cualquier plantilla con nombre + dorsal).
4. Con el link de cada jugador se buscan su QID (pageprops) y, por SPARQL, nacimiento, nacionalidad,
   foto, posición y sitelinks (proxy de fama, útil para elegir el jugador del día).

Los editores de la Wikipedia anotan "Última atualização: <fecha>" en la plantilla: se publica como
`source_updated` para medir qué tan fresco está cada plantel.
"""

import datetime
import json
import re
import urllib.parse
import urllib.request

PTWIKI_API = 'https://pt.wikipedia.org/w/api.php'
WIKIDATA_API = 'https://www.wikidata.org/w/api.php'

GENERIC_TEMPLATE = 'elenco atual de futebol'
# Plantillas "Elenco ..." que no son el plantel profesional masculino.
EXCLUDED_TEMPLATE_RE = re.compile(r'femin|sub-?\s?\d|\bbase\b|júnior|junior|juvenil|futsal|basquete|vôlei|volei', re.I)
POSITIONS = {
    'G': 'goleiro', 'GOL': 'goleiro', 'GK': 'goleiro',
    'LD': 'lateral-direito', 'LE': 'lateral-esquerdo', 'L': 'lateral', 'ALA': 'lateral',
    'Z': 'zagueiro', 'ZAG': 'zagueiro', 'DF': 'defensor', 'DEF': 'defensor',
    'V': 'volante', 'VOL': 'volante',
    'M': 'meio-campista', 'MC': 'meio-campista', 'MEI': 'meio-campista', 'MF': 'meio-campista',
    'MD': 'meio-campista', 'ME': 'meio-campista', 'MO': 'meia ofensivo', 'MA': 'meia ofensivo',
    'A': 'atacante', 'ATA': 'atacante', 'FW': 'atacante', 'PD': 'ponta-direita', 'PE': 'ponta-esquerda',
    'P': 'ponta', 'CA': 'centroavante',
}
MONTHS_PT = {m: i for i, m in enumerate(
    ['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho', 'julho', 'agosto', 'setembro',
     'outubro', 'novembro', 'dezembro'], start=1)}


def api_get(url, user_agent, timeout=30, **params):
    params.update(format='json', formatversion=2)
    req = urllib.request.Request(f'{url}?{urllib.parse.urlencode(params)}', headers={'User-Agent': user_agent})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def club_titles(qids, user_agent):
    """{QID: título del artículo en pt.wikipedia} (hasta 50 QIDs por pedido)."""
    titles = {}
    for i in range(0, len(qids), 50):
        data = api_get(WIKIDATA_API, user_agent, action='wbgetentities', ids='|'.join(qids[i:i + 50]),
                       props='sitelinks', sitefilter='ptwiki')
        for qid, ent in data.get('entities', {}).items():
            link = ent.get('sitelinks', {}).get('ptwiki')
            if link:
                titles[qid] = link['title']
    return titles


def page_wikitext(title, user_agent):
    data = api_get(PTWIKI_API, user_agent, action='parse', page=title, prop='wikitext', redirects=1)
    if 'error' in data:
        raise LookupError(f'{title}: {data["error"].get("info")}')
    return data['parse']['wikitext']


# --- Mini parser de wikitexto -------------------------------------------------------------------

def strip_noise(text):
    text = re.sub(r'<!--.*?-->', '', text, flags=re.S)
    text = re.sub(r'<ref[^>/]*/>', '', text)
    return re.sub(r'<ref[^>]*>.*?</ref>', '', text, flags=re.S)


def _match_braces(text, start):
    """Índice justo después del '}}' que cierra el '{{' en `start` (o None)."""
    depth, i, n = 0, start, len(text)
    while i < n - 1:
        pair = text[i:i + 2]
        if pair == '{{':
            depth += 1
            i += 2
        elif pair == '}}':
            depth -= 1
            i += 2
            if depth == 0:
                return i
        else:
            i += 1
    return None


def _split_top(inner):
    """Parte por '|' de primer nivel (fuera de {{ }} y [[ ]])."""
    parts, buf, depth_t, depth_l, i = [], [], 0, 0, 0
    while i < len(inner):
        two = inner[i:i + 2]
        if two == '{{':
            depth_t += 1; buf.append(two); i += 2; continue  # noqa: E702
        if two == '}}':
            depth_t -= 1; buf.append(two); i += 2; continue  # noqa: E702
        if two == '[[':
            depth_l += 1; buf.append(two); i += 2; continue  # noqa: E702
        if two == ']]':
            depth_l -= 1; buf.append(two); i += 2; continue  # noqa: E702
        ch = inner[i]
        if ch == '|' and depth_t == 0 and depth_l == 0:
            parts.append(''.join(buf)); buf = []  # noqa: E702
        else:
            buf.append(ch)
        i += 1
    parts.append(''.join(buf))
    return parts


def templates(text, name_re):
    """Todas las invocaciones (a cualquier profundidad) cuyo nombre matchea `name_re`:
    lista de (nombre, {param: valor})."""
    found = []
    for m in re.finditer(r'\{\{\s*([^{}|\n]+?)\s*(?=\||\}\})', text):
        name = m.group(1).replace('_', ' ').strip()
        if not name_re.search(name):
            continue
        end = _match_braces(text, m.start())
        if end is None:
            continue
        parts = _split_top(text[m.start() + 2:end - 2])
        params, pos = {}, 1
        for part in parts[1:]:
            if '=' in part and not part.lstrip().startswith('[['):
                k, v = part.split('=', 1)
                params[k.strip().lower()] = v.strip()
            else:
                params[str(pos)] = part.strip()
                pos += 1
        found.append((name, params))
    return found


def flag_code(value):
    """'{{BRAb}} [[X]]' -> 'BRA' (plantillas de bandera de la pt.wikipedia)."""
    m = re.search(r'\{\{\s*([A-Z]{3})b?\s*\}\}', value or '')
    return m.group(1) if m else None


WRAPPER_TEMPLATES = {'nowrap', 'nobr', 'small', 'nowrap begin'}
TOOLTIP_TEMPLATES = {'tooltip', 'abbr', 'tooltip2', 'h:title'}


def _resolve_template(m):
    inner = m.group(1)
    name, _, rest = inner.partition('|')
    name = name.strip().lower()
    if name in WRAPPER_TEMPLATES:
        return rest
    if name in TOOLTIP_TEMPLATES:
        return rest.split('|', 1)[0]
    return ''  # banderas, notas, etc.


def resolve_templates(value):
    """Resuelve de adentro hacia afuera: Nowrap -> contenido, Tooltip -> texto visible, resto -> ''.
    Los links [[a|b]] no se tocan (sus '|' no están entre llaves)."""
    pattern = re.compile(r'\{\{([^{}]*)\}\}')
    while True:
        new = pattern.sub(_resolve_template, value)
        if new == value:
            return new
        value = new


def parse_name(value):
    """'[[Agustín Rossi|Rossi]]' -> ('Rossi', 'Agustín Rossi'); texto plano -> (texto, None).
    {{Nowrap|{{Tooltip|Doma|Eduardo Vinicius Domachowski}}}} -> ('Doma', None); el nombre completo
    sale de tooltip_full_name."""
    if not value:
        return None, None
    value = resolve_templates(value)
    m = re.search(r'\[\[([^\[\]|#]+)(?:#[^\[\]|]*)?(?:\|([^\[\]]+))?\]\]', value)
    if m:
        target = m.group(1).strip()
        display = (m.group(2) or re.sub(r'\s*\([^)]*\)$', '', target)).strip()
    else:
        target, display = None, value
    display = re.sub(r'<small>.*?</small>', '', display, flags=re.S | re.I)  # "(c)", "(capitão)"
    display = re.sub(r'<[^>]+>', '', display).replace("'''", '').replace("''", '')
    display = re.sub(r'\s*\([^)]*\)?\s*$', '', display)
    display = re.sub(r'\s+', ' ', display).strip(' ,;')
    return (display or None), target


def _int(value):
    m = re.match(r'\s*(\d{1,3})\b', value or '')
    return int(m.group(1)) if m else None


def tooltip_full_name(value):
    tip = re.search(r'\{\{\s*[Tt]ooltip\s*\|([^{}|]+)\|([^{}|]+)', value or '')
    return tip.group(2).strip() if tip else None


def _player(num, pos, name_value, nat=None):
    name, title = parse_name(name_value)
    if not name:
        return None
    nat = nat or flag_code(name_value)
    code = re.sub(r'[^A-Za-z]', '', pos or '').upper() or None
    return {'name': name, 'wiki_title': title, 'number': _int(num), 'position_code': code,
            'position': POSITIONS.get(code) if code else None,
            'nationality_code': re.sub(r'[^A-Z]', '', (nat or '').upper()) or None,
            'full_name': tooltip_full_name(name_value)}


def players_from_generic(params):
    """Jugadores de {{Elenco atual de futebol}} (c<col>_j<n>_*), en orden de columna/fila."""
    slots = {}
    for key, value in params.items():
        m = re.fullmatch(r'c(\d+)_j(\d+)_(\w+)', key)
        if m:
            slots.setdefault((int(m.group(1)), int(m.group(2))), {})[m.group(3)] = value
    out = []
    for _, s in sorted(slots.items()):
        p = _player(s.get('num'), s.get('pos'), s.get('nome'), s.get('nac') or s.get('nat') or s.get('band'))
        if p:
            out.append(p)
    return out


PLAYER_ROW_RE = re.compile(r'(squad\d?|fs\d?|elenco|jogador)\s*(player|jogador|linha)|^fs\s?player$', re.I)


def players_from_rows(text):
    out = []
    for _, params in templates(text, PLAYER_ROW_RE):
        name = params.get('name') or params.get('nome')
        num = params.get('no') or params.get('nº') or params.get('num') or params.get('número')
        if not name:
            continue
        p = _player(num, params.get('pos'), name, params.get('nat') or params.get('nac'))
        if p:
            out.append(p)
    return out


def parse_squad(text):
    """Jugadores de un wikitexto (artículo o plantilla), sin duplicados."""
    text = strip_noise(text)
    players = []
    for _, params in templates(text, re.compile(rf'^{GENERIC_TEMPLATE}$', re.I)):
        players += players_from_generic(params)
    players += players_from_rows(text)
    seen, unique = set(), []
    for p in players:
        key = p['wiki_title'] or p['name']
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def squad_template_names(article_text):
    names = []
    for name, _ in templates(strip_noise(article_text), re.compile(r'^elenco\b', re.I)):
        if name.lower() != GENERIC_TEMPLATE and not EXCLUDED_TEMPLATE_RE.search(name) and name not in names:
            names.append(name)
    return names


def parse_updated(text):
    """'Última atualização: 3 de dezembro de 2026' -> date(2026, 12, 3)."""
    m = re.search(r'[ÚU]ltima atualiza[çc][ãa]o\s*:?\s*(?:em\s*)?(\d{1,2})º?\s+de\s+(\w+)\s+de\s+(\d{4})', text, re.I)
    if m and m.group(2).lower() in MONTHS_PT:
        try:
            return datetime.date(int(m.group(3)), MONTHS_PT[m.group(2).lower()], int(m.group(1)))
        except ValueError:
            return None
    m = re.search(r'[ÚU]ltima atualiza[çc][ãa]o\s*:?\s*(\d{1,2})/(\d{1,2})/(\d{4})', text, re.I)
    if m:
        try:
            return datetime.date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        except ValueError:
            return None
    return None


def search_templates(club_name, user_agent):
    data = api_get(PTWIKI_API, user_agent, action='query', list='search', srnamespace=10,
                   srsearch=f'intitle:Elenco {club_name}', srlimit=10)
    return [r['title'] for r in data.get('query', {}).get('search', [])]


def best_candidate(candidates, min_players):
    """candidates: [(jugadores, fecha o None, fuente)]. Tamaño válido > más fresca > más grande."""
    return max(candidates, key=lambda c: (len(c[0]) >= min_players, c[1] or datetime.date.min, len(c[0])))


def fetch_squad(article_title, club_name, user_agent, min_players=18):
    """(jugadores, fecha 'Última atualização' o None, de dónde salió)."""
    article = page_wikitext(article_title, user_agent)
    candidates = [(parse_squad(article), parse_updated(strip_noise(article)), article_title)]
    pages = [(f'Predefinição:{n}', False) for n in squad_template_names(article)]
    pages += [(t, True) for t in search_templates(club_name, user_agent)]
    seen = set()
    for page, must_mention_club in pages:
        name = page.split(':', 1)[-1]
        if page in seen or EXCLUDED_TEMPLATE_RE.search(name):
            continue
        seen.add(page)
        try:
            text = page_wikitext(page, user_agent)
        except LookupError:
            continue
        if must_mention_club and article_title not in text:
            continue
        players = parse_squad(text)
        if players:
            candidates.append((players, parse_updated(strip_noise(text)), page))
    return best_candidate(candidates, min_players)


# --- Enriquecimiento con Wikidata ---------------------------------------------------------------

def title_qids(titles, user_agent):
    """{título pedido: QID} vía pageprops de pt.wikipedia (sigue redirecciones)."""
    out = {}
    titles = [t for t in dict.fromkeys(titles) if t]
    for i in range(0, len(titles), 50):
        chunk = titles[i:i + 50]
        data = api_get(PTWIKI_API, user_agent, action='query', titles='|'.join(chunk), prop='pageprops',
                       ppprop='wikibase_item', redirects=1)
        q = data.get('query', {})
        alias = {}
        for step in q.get('normalized', []) + q.get('redirects', []):
            alias[step['to']] = alias.get(step['from'], step['from'])
        for page in q.get('pages', []):
            qid = page.get('pageprops', {}).get('wikibase_item')
            if not qid:
                continue
            title = page['title']
            original = title
            while original in alias:
                original = alias[original]
            out[original] = qid
            out[title] = qid
    return out


ENRICH_QUERY = """
SELECT ?p ?dob ?natLabel ?image ?posLabel ?sitelinks WHERE {
  VALUES ?p { %s }
  OPTIONAL { ?p wdt:P569 ?dob . }
  OPTIONAL { ?p wdt:P1532 ?nat1 . }
  OPTIONAL { ?p wdt:P27 ?nat2 . }
  BIND(COALESCE(?nat1, ?nat2) AS ?nat)
  OPTIONAL { ?p wdt:P18 ?image . }
  OPTIONAL { ?p wdt:P413 ?pos . }
  OPTIONAL { ?p wikibase:sitelinks ?sitelinks . }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "pt-br,pt,en". }
}
"""


def enrich(players, qids, rows):
    """Completa los jugadores con las filas SPARQL de ENRICH_QUERY (por QID)."""
    info = {}
    for row in rows:
        qid = row['p']['value'].rsplit('/', 1)[-1]
        d = info.setdefault(qid, {'birth_date': None, 'nationality': None, 'image': None,
                                  'wd_positions': [], 'sitelinks': 0})
        if 'dob' in row and not d['birth_date']:
            d['birth_date'] = row['dob']['value'][:10]
        nat = row.get('natLabel', {}).get('value')
        if nat and not re.fullmatch(r'Q\d+', nat) and not d['nationality']:
            d['nationality'] = nat
        if 'image' in row and not d['image']:
            d['image'] = row['image']['value'].replace('http://', 'https://', 1)
        pos = row.get('posLabel', {}).get('value')
        if pos and not re.fullmatch(r'Q\d+', pos) and pos not in d['wd_positions']:
            d['wd_positions'].append(pos)
        if 'sitelinks' in row:
            d['sitelinks'] = max(d['sitelinks'], int(row['sitelinks']['value']))
    out = []
    for p in players:
        qid = qids.get(p['wiki_title']) if p['wiki_title'] else None
        d = info.get(qid, {})
        out.append({
            'name': p['name'],
            'full_name': p.get('full_name') or (re.sub(r'\s*\([^)]*\)$', '', p['wiki_title']) if p['wiki_title'] else None),
            'qid': qid,
            'number': p['number'],
            'position': p['position'] or (d.get('wd_positions') or [None])[0],
            'position_code': p['position_code'],
            'birth_date': d.get('birth_date'),
            'nationality': d.get('nationality'),
            'nationality_code': p.get('nationality_code'),
            'image': d.get('image'),
            'sitelinks': d.get('sitelinks', 0),
            'wiki_title': p['wiki_title'],
        })
    return out
