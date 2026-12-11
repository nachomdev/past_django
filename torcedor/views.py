"""Endpoints de Desafio do Torcedor. Todo es opcional para la app: si algo falla, juega con su
snapshot local y oculta el ranking."""

import datetime
import hashlib
import json
import logging
import re

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.db.models.functions import Greatest
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import conf, legends, timeideal
from .models import BestScore, DailyClubStat, ResultSubmission

logger = logging.getLogger('torcedor')

INSTALL_ID_RE = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
SEED_RE = re.compile(r'^[A-Za-z0-9-]{8,64}$')
TIME_IDEAL = 'time-ideal'
TOP_SIZE = 50
RECORDS_CACHE_KEY = 'ranking:records'
CONTACT_EMAIL = 'astunino@gmail.com'
LEGAL_UPDATED = '10 de dezembro de 2026'


def error(message, status=400):
    return JsonResponse({'error': message}, status=status)


def install_hash(install_id):
    """El install_id es un UUID aleatorio del celular: con un sha256 alcanza para no guardarlo."""
    return hashlib.sha256(f'torcedor:{install_id}'.encode()).hexdigest()


def parse_date(value):
    try:
        return datetime.date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


@require_GET
def config_json(request):
    response = JsonResponse(conf.public_config(), json_dumps_params={'ensure_ascii': False})
    response['Cache-Control'] = 'public, max-age=3600'
    return response


@require_GET
def squads_json(request):
    """Respaldo de /static/torcedor/squads.json (en producción lo sirve nginx)."""
    path = settings.TORCEDOR_DATA_DIR / 'squads.json'
    if not path.is_file():
        raise Http404('squads.json todavía no fue generado')
    response = FileResponse(open(path, 'rb'), content_type='application/json')
    response['Cache-Control'] = 'public, max-age=3600'
    return response


@require_GET
def legends_json(request):
    """Ídolos históricos por club para el treino livre de Time Ideal (torcedor/config/legends.json).

    Jugador y etiqueta de cada nivel, del 1 a la Lenda. Se editan en el admin (LegendClub) sin sacar
    una versión nueva de la app; sin nada cargado, sale de torcedor/config/legends.json.
    """
    return legends_response('lenda')


@require_GET
def legends_gimnasia_json(request):
    """Lo mismo para la app "Gimnasia - Leyenda"."""
    return legends_response('gimnasia')


def legends_response(app):
    response = JsonResponse(legends.payload(app), json_dumps_params={'ensure_ascii': False})
    response['Cache-Control'] = 'public, max-age=300'
    return response


def read_submission(request):
    """Lo común a los POST de la app: rate limits, JSON e install_id. Devuelve (data, hash, None) o
    (None, None, respuesta de error)."""
    ip_limit, ip_window = conf.setting('RATE_LIMIT_IP')
    if conf.rate_limited(f'ip:{conf.client_ip(request)}', ip_limit, ip_window):
        return None, None, error('rate limit', 429)

    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return None, None, error('JSON inválido')
    if not isinstance(data, dict):
        return None, None, error('JSON inválido')

    install_id = data.get('install_id')
    if not isinstance(install_id, str) or not INSTALL_ID_RE.match(install_id):
        return None, None, error('install_id inválido')
    ihash = install_hash(install_id)

    inst_limit, inst_window = conf.setting('RATE_LIMIT_INSTALL')
    if conf.rate_limited(f'install:{ihash}', inst_limit, inst_window):
        return None, None, error('rate limit', 429)
    return data, ihash, None


@csrf_exempt
@require_POST
def api_result(request):
    data, ihash, failed = read_submission(request)
    if failed:
        return failed

    game = conf.games_by_id().get(data.get('game'))
    if game is None:
        return error('game inválido')
    club = data.get('club')
    if club not in conf.clubs_by_slug():
        return error('club inválido')
    day = parse_date(data.get('date'))
    if day is None:
        return error('date inválida')
    if abs((day - conf.today_sp()).days) > 1:
        return error('date fuera de rango')
    if game['id'] == TIME_IDEAL:
        return save_time_ideal(data, ihash, day, club)

    solved = data.get('solved')
    if not isinstance(solved, bool):
        return error('solved inválido')
    attempts = data.get('attempts')
    if isinstance(attempts, bool) or not isinstance(attempts, int) or not 1 <= attempts <= game['max_attempts']:
        return error('attempts inválido')

    try:
        with transaction.atomic():
            ResultSubmission.objects.create(install_hash=ihash, date=day, game=game['id'])
            stat, _ = DailyClubStat.objects.get_or_create(date=day, game=game['id'], club=club)
            DailyClubStat.objects.filter(pk=stat.pk).update(
                plays=F('plays') + 1,
                solved=F('solved') + (1 if solved else 0),
                attempts_sum=F('attempts_sum') + (attempts if solved else 0),
            )
    except IntegrityError:
        return JsonResponse({'status': 'duplicate'})
    return JsonResponse({'status': 'ok'})


def save_time_ideal(data, ihash, day, club):
    """Desafío del día de Time Ideal: el puntaje sale de repetir la partida, no del que manda la app."""
    try:
        result = timeideal.replay_daily(day.isoformat(), data.get('history'))
    except ValueError as e:
        return error(str(e))
    claimed = data.get('score')
    if claimed != result.score:
        logger.warning('time-ideal: puntaje informado %r != recalculado %s (%s)', claimed, result.score, day)
    try:
        with transaction.atomic():
            ResultSubmission.objects.create(install_hash=ihash, date=day, game=TIME_IDEAL, club=club,
                                            score=result.score)
            stat, _ = DailyClubStat.objects.get_or_create(date=day, game=TIME_IDEAL, club=club)
            DailyClubStat.objects.filter(pk=stat.pk).update(
                plays=F('plays') + 1,
                score_sum=F('score_sum') + result.score,
                best_score=Greatest(F('best_score'), result.score),
            )
    except IntegrityError:
        return JsonResponse({'status': 'duplicate'})
    return JsonResponse({'status': 'ok', 'score': result.score})


@csrf_exempt
@require_POST
def api_record(request):
    """Récord del juego libre para el ranking general: repite la partida desde su seed y guarda el
    puntaje solo si supera el de esa instalación."""
    data, ihash, failed = read_submission(request)
    if failed:
        return failed
    club = data.get('club')
    if not isinstance(club, str) or club not in conf.clubs_by_slug():
        return error('club inválido')
    seed = data.get('seed')
    if not isinstance(seed, str) or not SEED_RE.match(seed):
        return error('seed inválido')
    try:
        result = timeideal.replay('FREE', seed, data.get('history'))
    except ValueError as e:
        return error(str(e))
    if data.get('score') != result.score:
        logger.warning('record: puntaje informado %r != recalculado %s', data.get('score'), result.score)

    now = timezone.now()
    values = {'club': club, 'score': result.score, 'level': result.best_level, 'updated_at': now}
    record, created = BestScore.objects.get_or_create(install_hash=ihash, defaults=values)
    if not created and not BestScore.objects.filter(pk=record.pk, score__lt=result.score).update(**values):
        BestScore.objects.filter(pk=record.pk).update(updated_at=now)
        return JsonResponse({'status': 'kept', 'score': record.score})
    conf.cache().delete(RECORDS_CACHE_KEY)
    return JsonResponse({'status': 'ok', 'score': result.score})


@require_GET
def api_records(request):
    """Ranking general (de todos los tiempos): mejores puntajes, anónimos. Con el header
    X-Install-Id agrega "me" y no se cachea."""
    payload = conf.cache().get(RECORDS_CACHE_KEY)
    if payload is None:
        top = BestScore.objects.order_by('-score', 'updated_at', 'pk').values('club', 'score', 'level')[:TOP_SIZE]
        payload = {'top': list(top), 'players': BestScore.objects.count()}
        conf.cache().set(RECORDS_CACHE_KEY, payload, conf.setting('RANKING_CACHE_SECONDS'))
    install_id = request.headers.get('X-Install-Id', '')
    if INSTALL_ID_RE.match(install_id):
        mine = BestScore.objects.filter(install_hash=install_hash(install_id)).first()
        if mine:
            ahead = BestScore.objects.filter(score__gt=mine.score).count()
            ahead += BestScore.objects.filter(score=mine.score, updated_at__lt=mine.updated_at).count()
            payload = {**payload, 'me': {'rank': ahead + 1, 'of': BestScore.objects.count(),
                                         'score': mine.score, 'level': mine.level, 'club': mine.club}}
    response = JsonResponse(payload)
    if install_id:
        response['Cache-Control'] = 'private, no-store'
    else:
        response['Cache-Control'] = f"public, max-age={conf.setting('RANKING_CACHE_SECONDS')}"
    return response


@require_GET
def api_ranking(request):
    games = conf.games_by_id()
    game_id = request.GET.get('game') or next(iter(games))
    if game_id not in games:
        return error('game inválido')
    today = conf.today_sp()
    day = parse_date(request.GET.get('date')) if request.GET.get('date') else today
    if day is None:
        return error('date inválida')
    if day > today + datetime.timedelta(days=1):
        return error('date fuera de rango')

    key = f'ranking:{game_id}:{day.isoformat()}'
    payload = conf.cache().get(key)
    if payload is None:
        payload = build_ranking(day, game_id)
        conf.cache().set(key, payload, conf.setting('RANKING_CACHE_SECONDS'))
    # La posición propia (header X-Install-Id) no se cachea: es por instalación.
    install_id = request.headers.get('X-Install-Id', '')
    me = None
    if game_id == TIME_IDEAL and INSTALL_ID_RE.match(install_id):
        me = my_rank(day, install_hash(install_id))
    if me is not None:
        payload = {**payload, 'me': me}
    response = JsonResponse(payload, json_dumps_params={'ensure_ascii': False})
    if install_id:
        response['Cache-Control'] = 'private, no-store'
    else:
        response['Cache-Control'] = f"public, max-age={conf.setting('RANKING_CACHE_SECONDS')}"
    return response


def my_rank(day, ihash):
    mine = ResultSubmission.objects.filter(install_hash=ihash, date=day, game=TIME_IDEAL, score__isnull=False).first()
    if mine is None:
        return None
    today = ResultSubmission.objects.filter(date=day, game=TIME_IDEAL, score__isnull=False)
    return {
        'rank': today.filter(score__gt=mine.score).count() + 1,
        'of': today.count(),
        'score': mine.score,
        'club': mine.club,
    }


def build_ranking(day, game_id):
    if game_id == TIME_IDEAL:
        return build_score_ranking(day)
    min_plays = conf.load_config()['ranking']['min_plays']
    clubs = conf.clubs_by_slug()
    rows = []
    for s in DailyClubStat.objects.filter(date=day, game=game_id, plays__gte=min_plays):
        if s.club not in clubs:
            continue
        rows.append({
            'club': s.club,
            'name': clubs[s.club]['name'],
            'plays': s.plays,
            'solved_pct': round(100 * s.solved / s.plays, 1),
            'avg_attempts': round(s.attempts_sum / s.solved, 2) if s.solved else None,
        })
    rows.sort(key=lambda r: (-r['solved_pct'], r['avg_attempts'] if r['avg_attempts'] is not None else 99, -r['plays']))
    return {'date': day.isoformat(), 'game': game_id, 'min_plays': min_plays, 'clubs': rows}


def build_score_ranking(day):
    """Torcidas por promedio de puntos (con mínimo de partidas) y top individual anónimo (club + puntaje)."""
    min_plays = conf.load_config()['ranking']['min_plays']
    clubs = conf.clubs_by_slug()
    rows = []
    for s in DailyClubStat.objects.filter(date=day, game=TIME_IDEAL, plays__gte=min_plays):
        if s.club not in clubs:
            continue
        rows.append({
            'club': s.club,
            'name': clubs[s.club]['name'],
            'plays': s.plays,
            'avg_score': round(s.score_sum / s.plays, 1),
            'best_score': s.best_score,
        })
    rows.sort(key=lambda r: (-r['avg_score'], -r['plays']))
    top = [
        {'club': club, 'score': score}
        for club, score in ResultSubmission.objects
        .filter(date=day, game=TIME_IDEAL, score__isnull=False)
        .order_by('-score', 'created_at', 'pk')
        .values_list('club', 'score')[:TOP_SIZE]
        if club in clubs
    ]
    return {'date': day.isoformat(), 'game': TIME_IDEAL, 'min_plays': min_plays, 'clubs': rows, 'top': top}


def legal_context():
    return {'contact_email': CONTACT_EMAIL, 'updated': LEGAL_UPDATED}


@require_GET
def privacidade(request):
    return render(request, 'torcedor/privacidade.html', legal_context())


@require_GET
def termos(request):
    return render(request, 'torcedor/termos.html', legal_context())


@require_GET
def app_ads_txt(request):
    pub_id = conf.load_config()['admob_pub_id']
    # f08c47fec0942fa0 es el ID público de Google en el registro de autoridades de certificación (TAG).
    return HttpResponse(f'google.com, {pub_id}, DIRECT, f08c47fec0942fa0\n', content_type='text/plain')
