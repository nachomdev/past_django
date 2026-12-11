import datetime
import json
import os
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.utils import timezone

from torcedor import conf, legends, ptwiki, squads, timeideal
from torcedor.views import install_hash
from torcedor.models import BestScore, DailyClubStat, LegendClub, ResultSubmission

TODAY = datetime.date(2026, 12, 4)
REAL_TODAY_SP = conf.today_sp  # antes de que BaseTest lo reemplace
TEST_SETTINGS = dict(
    STORAGES={'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}},
    CACHES={
        'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'},
        'torcedor': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'torcedor-tests'},
    },
)


def torcedor_settings(**overrides):
    return {**settings.TORCEDOR, **overrides}


@override_settings(**TEST_SETTINGS)
class BaseTest(TestCase):
    def setUp(self):
        conf.cache().clear()
        patcher = mock.patch('torcedor.conf.today_sp', return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post_result(self, ip='203.0.113.1', **fields):
        data = {'install_id': 'a1b2c3d4-0000-4000-8000-000000000001', 'date': TODAY.isoformat(),
                'game': 'quem-e', 'club': 'flamengo', 'solved': True, 'attempts': 3}
        data.update(fields)
        return self.client.post('/torcedor/api/result', json.dumps(data), content_type='application/json',
                                HTTP_CF_CONNECTING_IP=ip)


class ConfigAndPagesTests(BaseTest):
    def test_legends_json(self):
        r = self.client.get('/torcedor/legends.json')
        self.assertEqual(r.status_code, 200)
        self.assertIn('public', r['Cache-Control'])
        clubs = r.json()['clubs']
        slugs = {c['slug'] for c in self.client.get('/torcedor/config.json').json()['clubs']}
        self.assertTrue(set(clubs) <= slugs, set(clubs) - slugs)
        for slug, club in clubs.items():
            names = [p['name'] for p in club['players']]
            self.assertTrue(9 <= len(names) <= timeideal.LENDA_LEVEL, slug)
            self.assertEqual(len(names), len(set(names)), f'{slug} repite nombres')

    def test_legends_come_from_admin(self):
        """La migración carga Flamengo y Gimnasia tal cual estaban en los archivos, con sus etiquetas."""
        file_players = legends.load_file('lenda')['clubs']['flamengo']['players']
        flamengo = self.client.get('/torcedor/legends.json').json()['clubs']['flamengo']
        self.assertEqual(flamengo['players'], file_players)
        self.assertEqual(flamengo['name'], 'Flamengo')
        self.assertEqual(flamengo['titles'], legends.APPS['lenda'][1])
        self.assertNotIn('titles', self.client.get('/torcedor/legends.json').json()['clubs']['vasco'])

        r = self.client.get('/torcedor/gimnasia/legends.json')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(list(r.json()['clubs']), ['gimnasia-lp'])
        gelp = r.json()['clubs']['gimnasia-lp']
        self.assertEqual(gelp['players'], legends.load_file('gimnasia')['clubs']['gimnasia-lp']['players'])
        self.assertEqual(gelp['titles'][-1], 'Leyenda')

    def test_admin_edit_changes_payload(self):
        from django.contrib.auth.models import User
        User.objects.create_superuser('admin', 'admin@example.com', 'x')
        self.client.force_login(User.objects.get(username='admin'))
        club = LegendClub.objects.get(app='lenda', slug='flamengo')
        levels = list(club.levels.order_by('level'))
        data = {'app': 'lenda', 'slug': 'flamengo', 'name': 'Flamengo',
                'levels-TOTAL_FORMS': '14', 'levels-INITIAL_FORMS': '14',
                'levels-MIN_NUM_FORMS': '0', 'levels-MAX_NUM_FORMS': '14'}
        for i, lv in enumerate(levels):
            data |= {f'levels-{i}-id': lv.id, f'levels-{i}-club': club.id, f'levels-{i}-level': lv.level,
                     f'levels-{i}-name': lv.name, f'levels-{i}-full_name': lv.full_name,
                     f'levels-{i}-title': lv.title}
        data['levels-0-name'] = 'Adriano'
        data['levels-0-title'] = 'Garoto'
        url = f'/admin/torcedor/legendclub/{club.id}/change/'
        self.assertEqual(self.client.post(url, data).status_code, 302)
        flamengo = self.client.get('/torcedor/legends.json').json()['clubs']['flamengo']
        self.assertEqual(flamengo['players'][0], {'name': 'Adriano'})
        self.assertEqual(flamengo['titles'][0], 'Garoto')

        data['levels-13-DELETE'] = 'on'  # sin la Lenda
        r = self.client.post(url, data)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'un jugador por nivel')

    def test_fixed_club_exists(self):
        data = self.client.get('/torcedor/config.json').json()
        if data.get('fixed_club'):
            self.assertIn(data['fixed_club'], {c['slug'] for c in data['clubs']})

    def test_config_json(self):
        r = self.client.get('/torcedor/config.json')
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertNotIn('_comment', data)
        self.assertEqual(len(data['clubs']), 20)
        self.assertEqual(len({c['slug'] for c in data['clubs']}), 20)
        for c in data['clubs']:
            for key in ('slug', 'name', 'qid', 'primary_color', 'secondary_color', 'news_query'):
                self.assertTrue(c.get(key), f'{c["slug"]} sin {key}')
            self.assertRegex(c['primary_color'], r'^#[0-9A-F]{6}$')
            self.assertRegex(c['qid'], r'^Q\d+$')
        self.assertIn('min_app_version', data)
        self.assertIn('features', data)

    def test_ambiguous_clubs_have_exclusions(self):
        clubs = conf.clubs_by_slug()
        for slug in ('remo', 'santos', 'vitoria', 'bahia', 'internacional', 'botafogo', 'athletico-pr', 'atletico-mg'):
            self.assertIn(' -', clubs[slug]['news_query'], slug)
        self.assertIn('-Athletico', clubs['atletico-mg']['news_query'])
        self.assertIn('-"Atlético-MG"', clubs['athletico-pr']['news_query'])

    def test_legal_pages(self):
        for url in ('/torcedor/privacidade', '/torcedor/termos'):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200)
            self.assertContains(r, 'astunino@gmail.com')
            self.assertContains(r, 'lang="pt-BR"')
        self.assertContains(self.client.get('/torcedor/privacidade'), 'AdMob')

    def test_app_ads_txt(self):
        r = self.client.get('/app-ads.txt')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r['Content-Type'], 'text/plain')
        self.assertEqual(r.content.decode(), 'google.com, pub-0000000000000000, DIRECT, f08c47fec0942fa0\n')


class ResultTests(BaseTest):
    def stat(self, club='flamengo', day=TODAY):
        return DailyClubStat.objects.get(date=day, game='quem-e', club=club)

    def test_accepts_and_aggregates(self):
        self.assertEqual(self.post_result().json(), {'status': 'ok'})
        self.post_result(install_id='install-0002', solved=False, attempts=6)
        s = self.stat()
        self.assertEqual((s.plays, s.solved, s.attempts_sum), (2, 1, 3))

    def test_stores_only_hash(self):
        self.post_result()
        sub = ResultSubmission.objects.get()
        self.assertEqual(len(sub.install_hash), 64)
        self.assertNotIn('a1b2c3d4', sub.install_hash)

    def test_dedupe_same_install_date_game(self):
        self.post_result()
        r = self.post_result(club='palmeiras', attempts=1)
        self.assertEqual(r.json(), {'status': 'duplicate'})
        self.assertEqual(self.stat().plays, 1)
        self.assertFalse(DailyClubStat.objects.filter(club='palmeiras').exists())
        self.assertEqual(ResultSubmission.objects.count(), 1)

    def test_same_install_other_day_counts(self):
        self.post_result()
        yesterday = TODAY - datetime.timedelta(days=1)
        self.assertEqual(self.post_result(date=yesterday.isoformat()).json(), {'status': 'ok'})
        self.assertEqual(self.stat(day=yesterday).plays, 1)

    def test_date_window(self):
        for delta, ok in ((-2, False), (-1, True), (0, True), (1, True), (2, False)):
            day = (TODAY + datetime.timedelta(days=delta)).isoformat()
            r = self.post_result(install_id=f'install-delta{delta + 10}', date=day)
            self.assertEqual(r.status_code, 200 if ok else 400, f'delta {delta}')

    def test_today_uses_sao_paulo(self):
        # 02:30 UTC del 5/12 todavía es 4/12 en São Paulo (UTC-3).
        utc = datetime.datetime(2026, 12, 5, 2, 30, tzinfo=datetime.timezone.utc)
        with mock.patch('torcedor.conf.datetime') as m:
            m.datetime.now.side_effect = lambda tz=None: utc.astimezone(tz)
            self.assertEqual(REAL_TODAY_SP(), TODAY)

    def test_validation(self):
        bad = [
            {'install_id': 'short'}, {'install_id': 'has spaces in it'}, {'install_id': 123},
            {'game': 'otro'}, {'club': 'boca'}, {'solved': 'yes'},
            {'attempts': 0}, {'attempts': 7}, {'attempts': True}, {'attempts': '3'},
            {'date': '2026-13-01'}, {'date': None},
        ]
        for i, fields in enumerate(bad):
            fields.setdefault('install_id', f'install-bad{i:03d}')
            self.assertEqual(self.post_result(**fields).status_code, 400, fields)
        self.assertEqual(DailyClubStat.objects.count(), 0)

    def test_bad_json_and_method(self):
        r = self.client.post('/torcedor/api/result', 'no json', content_type='application/json')
        self.assertEqual(r.status_code, 400)
        r = self.client.post('/torcedor/api/result', '[1]', content_type='application/json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.get('/torcedor/api/result').status_code, 405)


class RateLimitTests(BaseTest):
    @override_settings(TORCEDOR=torcedor_settings(RATE_LIMIT_INSTALL=(3, 3600)))
    def test_per_install(self):
        codes = [self.post_result(ip=f'198.51.100.{i}', date=(TODAY - datetime.timedelta(days=i % 2)).isoformat()).status_code
                 for i in range(5)]
        self.assertEqual(codes[3:], [429, 429])

    @override_settings(TORCEDOR=torcedor_settings(RATE_LIMIT_IP=(3, 3600)))
    def test_per_ip(self):
        codes = [self.post_result(install_id=f'install-ip{i:04d}').status_code for i in range(4)]
        self.assertEqual(codes, [200, 200, 200, 429])
        self.assertEqual(self.post_result(install_id='install-other-ip', ip='192.0.2.9').status_code, 200)

    @override_settings(TORCEDOR=torcedor_settings(RATE_LIMIT_IP=(2, 3600)))
    def test_ip_from_x_forwarded_for(self):
        for i in range(2):
            self.client.post('/torcedor/api/result', '{}', content_type='application/json',
                             HTTP_X_FORWARDED_FOR='192.0.2.50, 10.0.0.1')
        r = self.client.post('/torcedor/api/result', '{}', content_type='application/json',
                             HTTP_X_FORWARDED_FOR='192.0.2.50, 10.0.0.1')
        self.assertEqual(r.status_code, 429)


class RankingTests(BaseTest):
    def make(self, club, plays, solved, attempts_sum, day=TODAY):
        DailyClubStat.objects.create(date=day, game='quem-e', club=club, plays=plays, solved=solved,
                                     attempts_sum=attempts_sum)

    def test_ranking(self):
        self.make('flamengo', 20, 10, 30)
        self.make('palmeiras', 10, 8, 16)
        self.make('santos', 9, 9, 9)  # menos de min_plays (10)
        self.make('remo', 12, 0, 0)
        r = self.client.get(f'/torcedor/api/ranking?date={TODAY}&game=quem-e')
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data['min_plays'], 10)
        self.assertEqual([c['club'] for c in data['clubs']], ['palmeiras', 'flamengo', 'remo'])
        pal = data['clubs'][0]
        self.assertEqual((pal['plays'], pal['solved_pct'], pal['avg_attempts']), (10, 80.0, 2.0))
        self.assertIsNone(data['clubs'][2]['avg_attempts'])

    def test_defaults_and_cache(self):
        self.make('flamengo', 10, 5, 10)
        first = self.client.get('/torcedor/api/ranking').json()
        self.assertEqual((first['date'], first['game']), (TODAY.isoformat(), 'quem-e'))
        DailyClubStat.objects.filter(club='flamengo').update(plays=50)
        self.assertEqual(self.client.get('/torcedor/api/ranking').json(), first)  # cacheado
        conf.cache().clear()
        self.assertEqual(self.client.get('/torcedor/api/ranking').json()['clubs'][0]['plays'], 50)

    def test_invalid_params(self):
        self.assertEqual(self.client.get('/torcedor/api/ranking?game=otro').status_code, 400)
        self.assertEqual(self.client.get('/torcedor/api/ranking?date=ayer').status_code, 400)
        self.assertEqual(self.client.get('/torcedor/api/ranking?date=2027-01-01').status_code, 400)



def play_daily(date_iso, max_moves, pattern='LDRD', mode='DAILY'):
    """Mismo jugador automático que MergeEngineTest.play en la app."""
    g = timeideal.Game(mode, date_iso)
    history = ''
    i = 0
    while not g.over and g.moves < max_moves:
        for d in [pattern[(i + k) % len(pattern)] for k in range(len(pattern))] + list('UDLR'):
            if g.move(d):
                history += d
                break
        else:
            break
        i += 1
    return g, history


class TimeIdealReplayTests(TestCase):
    def test_matches_app_engine(self):
        # Vector compartido con MergeEngineTest.matchesBackendReplay (app Android).
        g, history = play_daily('2026-12-09', 10_000)
        self.assertEqual((g.score, g.moves, g.over), (7064, 488, True))
        self.assertTrue(history.startswith('LDRDLDRLLDRD'))
        self.assertEqual(timeideal.replay_daily('2026-12-09', history).score, 7064)

    def test_rejects_impossible_histories(self):
        for bad in ('', 'X', 'LDRU' * 40000, None, 12):
            with self.assertRaises(ValueError):
                timeideal.replay_daily('2026-12-09', bad)
        # Una jugada que no mueve nada la app no la registra: si aparece, la historia es falsa.
        for d in 'UDLR':
            if not timeideal.Game('DAILY', '2026-12-09').move(d):
                with self.assertRaises(ValueError):
                    timeideal.replay_daily('2026-12-09', d)
        _, history = play_daily('2026-12-09', 10_000)
        with self.assertRaises(ValueError):  # jugadas después del fin de la partida
            timeideal.replay_daily('2026-12-09', history + 'L')

    def test_daily_seed_differs_by_date(self):
        a = timeideal.Game('DAILY', '2026-12-09').cells
        b = timeideal.Game('DAILY', '2026-12-10').cells
        self.assertNotEqual(a, b)


class MaxLevelTests(TestCase):
    def test_keeps_going_after_lenda(self):
        """Partida que pasa la Lenda (nivel 14) y llega a 65.536, encontrada por un buscador automático."""
        history = (Path(__file__).parent / 'testdata' / 'lenda_65536.txt').read_text().strip()
        result = timeideal.replay('FREE', 'lenda-1', history)
        self.assertEqual((result.best_level, result.score, result.moves), (16, 971244, 29817))
        with self.assertRaises(ValueError):
            timeideal.replay('FREE', 'lenda-2', history)

    def test_max_level_does_not_merge(self):
        g = timeideal.Game('FREE', 'x')
        g.cells = [timeideal.MAX_LEVEL] * 2 + [0] * 14
        self.assertTrue(g.move('R'))
        self.assertEqual(g.cells[2:4], [timeideal.MAX_LEVEL] * 2)


class RecordsTests(BaseTest):
    SEED = '0b8c1f9e-0000-4000-8000-000000000001'

    def post_record(self, history, install='install-00000001', seed=SEED, club='flamengo', score=None):
        data = {'install_id': install, 'club': club, 'seed': seed, 'history': history, 'score': score, 'app_version': 2}
        return self.client.post('/torcedor/api/record', json.dumps(data), content_type='application/json',
                                HTTP_CF_CONNECTING_IP='203.0.113.9')

    def test_keeps_only_the_best_recomputed_score(self):
        g1, h1 = play_daily(self.SEED, 40, mode='FREE')
        g2, h2 = play_daily(self.SEED, 90, mode='FREE')
        self.assertEqual(self.post_record(h1, score=999_999).json(), {'status': 'ok', 'score': g1.score})
        self.assertEqual(self.post_record(h2).json(), {'status': 'ok', 'score': g2.score})
        self.assertEqual(self.post_record(h1).json(), {'status': 'kept', 'score': g2.score})
        best = BestScore.objects.get()
        self.assertEqual((best.score, best.level, best.club), (g2.score, g2.best_level, 'flamengo'))
        self.assertNotIn('install-00000001', best.install_hash)

    def test_invalid(self):
        _, h = play_daily(self.SEED, 40, mode='FREE')
        for bad in (dict(history='LXR'), dict(history=None), dict(history=h, seed='x'), dict(history=h, seed=None),
                    dict(history=h, club='nao-existe'), dict(history=h, club=[]), dict(history=h, install='x')):
            self.assertEqual(self.post_record(**bad).status_code, 400, bad)
        self.assertFalse(BestScore.objects.exists())

    def test_ranking_and_my_position(self):
        for n, score in enumerate([100, 900, 500]):
            BestScore.objects.create(install_hash=install_hash(f'install-{n:08d}'), club='flamengo', score=score,
                                     level=5, updated_at=timezone.now())
        r = self.client.get('/torcedor/api/records')
        self.assertIn('public', r['Cache-Control'])
        self.assertEqual(r.json(), {'players': 3, 'top': [{'club': 'flamengo', 'score': s, 'level': 5} for s in (900, 500, 100)]})
        r = self.client.get('/torcedor/api/records', HTTP_X_INSTALL_ID='install-00000002')
        self.assertEqual(r['Cache-Control'], 'private, no-store')
        self.assertEqual(r.json()['me'], {'rank': 2, 'of': 3, 'score': 500, 'level': 5, 'club': 'flamengo'})
        self.assertNotIn('me', self.client.get('/torcedor/api/records').json())


class TimeIdealApiTests(BaseTest):
    def post_score(self, history, club='flamengo', install='a1b2c3d4-0000-4000-8000-000000000001', score=None, **extra):
        data = {'install_id': install, 'date': TODAY.isoformat(), 'game': 'time-ideal', 'club': club,
                'history': history, 'score': score, 'app_version': 3, **extra}
        return self.client.post('/torcedor/api/result', json.dumps(data), content_type='application/json',
                                HTTP_CF_CONNECTING_IP='203.0.113.9')

    def test_score_is_recomputed(self):
        g, history = play_daily(TODAY.isoformat(), 60)
        r = self.post_score(history, score=999_999)  # mentir no sirve
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {'status': 'ok', 'score': g.score})
        sub = ResultSubmission.objects.get(game='time-ideal')
        self.assertEqual((sub.club, sub.score), ('flamengo', g.score))
        stat = DailyClubStat.objects.get(game='time-ideal', club='flamengo')
        self.assertEqual((stat.plays, stat.score_sum, stat.best_score), (1, g.score, g.score))
        self.assertEqual(self.post_score(history).json(), {'status': 'duplicate'})

    def test_best_score_and_sum(self):
        g1, h1 = play_daily(TODAY.isoformat(), 30)
        g2, h2 = play_daily(TODAY.isoformat(), 80)
        self.post_score(h2, install='install-0000002')
        self.post_score(h1, install='install-0000001')
        stat = DailyClubStat.objects.get(game='time-ideal', club='flamengo')
        self.assertEqual((stat.plays, stat.score_sum, stat.best_score), (2, g1.score + g2.score, g2.score))

    def test_invalid(self):
        self.assertEqual(self.post_score('LXR').status_code, 400)
        self.assertEqual(self.post_score('').status_code, 400)
        _, history = play_daily(TODAY.isoformat(), 20)
        # Una partida de otro día no coincide con el seed de hoy (casi seguro falla en alguna jugada).
        _, other = play_daily((TODAY - datetime.timedelta(days=5)).isoformat(), 400)
        self.assertEqual(self.post_score(other).status_code, 400)
        self.assertEqual(self.post_score(history, club='nao-existe').status_code, 400)
        self.assertEqual(self.post_score(history, date='2026-11-01').status_code, 400)
        self.assertFalse(ResultSubmission.objects.exists())

    def sub(self, n, club, score):
        ResultSubmission.objects.create(install_hash=install_hash(f'install-{n:08d}'), date=TODAY, game='time-ideal',
                                        club=club, score=score)

    def test_ranking_clubs_and_top(self):
        DailyClubStat.objects.create(date=TODAY, game='time-ideal', club='flamengo', plays=20, score_sum=20_000, best_score=4000)
        DailyClubStat.objects.create(date=TODAY, game='time-ideal', club='palmeiras', plays=10, score_sum=15_000, best_score=3000)
        DailyClubStat.objects.create(date=TODAY, game='time-ideal', club='santos', plays=9, score_sum=90_000, best_score=9000)
        DailyClubStat.objects.create(date=TODAY, game='quem-e', club='remo', plays=50, solved=50)
        for n, (club, score) in enumerate([('flamengo', 500), ('santos', 9000), ('palmeiras', 3000), ('flamengo', 4000)]):
            self.sub(n, club, score)
        r = self.client.get('/torcedor/api/ranking?game=time-ideal')
        self.assertEqual(r.status_code, 200)
        self.assertIn('public', r['Cache-Control'])
        data = r.json()
        self.assertEqual([c['club'] for c in data['clubs']], ['palmeiras', 'flamengo'])  # santos: < min_plays
        self.assertEqual(data['clubs'][0], {'club': 'palmeiras', 'name': 'Palmeiras', 'plays': 10,
                                            'avg_score': 1500.0, 'best_score': 3000})
        self.assertEqual(data['top'], [{'club': 'santos', 'score': 9000}, {'club': 'flamengo', 'score': 4000},
                                       {'club': 'palmeiras', 'score': 3000}, {'club': 'flamengo', 'score': 500}])
        self.assertNotIn('me', data)

    def test_my_rank_is_private(self):
        for n, score in enumerate([100, 900, 500, 700]):
            self.sub(n, 'flamengo', score)
        r = self.client.get('/torcedor/api/ranking?game=time-ideal', HTTP_X_INSTALL_ID='install-00000002')
        self.assertEqual(r['Cache-Control'], 'private, no-store')
        self.assertEqual(r.json()['me'], {'rank': 3, 'of': 4, 'score': 500, 'club': 'flamengo'})
        # Sin partida hoy: sin "me", pero tampoco cacheable en público.
        r = self.client.get('/torcedor/api/ranking?game=time-ideal', HTTP_X_INSTALL_ID='install-99999999')
        self.assertNotIn('me', r.json())
        self.assertEqual(r['Cache-Control'], 'private, no-store')
        # El cacheado compartido no se contamina con el "me" de nadie.
        self.assertNotIn('me', self.client.get('/torcedor/api/ranking?game=time-ideal').json())

def player(i):
    return {'name': f'Jogador {i}', 'full_name': None, 'qid': f'Q{i}', 'number': i, 'position': 'goleiro',
            'position_code': 'G', 'birth_date': '2000-01-01', 'nationality': 'Brasil', 'nationality_code': 'BRA',
            'image': None, 'sitelinks': 3, 'wiki_title': f'Jogador {i}'}


CLUBS = [{'slug': 'a', 'name': 'A', 'qid': 'Q1'}, {'slug': 'b', 'name': 'B', 'qid': 'Q2'},
         {'slug': 'c', 'name': 'C', 'qid': 'Q3'}]


class SanityCheckTests(TestCase):
    def test_check_club(self):
        self.assertEqual(squads.check_club(25, 0), (True, 'ok'))
        self.assertTrue(squads.check_club(18, 0)[0])
        self.assertTrue(squads.check_club(45, 0)[0])
        self.assertFalse(squads.check_club(17, 0)[0])
        self.assertFalse(squads.check_club(46, 0)[0])
        self.assertTrue(squads.check_club(21, 30)[0])   # caída del 30% exacto: pasa
        self.assertFalse(squads.check_club(20, 30)[0])  # más del 30%
        self.assertTrue(squads.check_club(40, 20)[0])   # subir no es problema

    def test_merge_keeps_previous_on_failure(self):
        previous = {'clubs': {
            'a': {'name': 'A', 'qid': 'Q1', 'updated_at': 'old', 'players': [player(i) for i in range(30)]},
            'b': {'name': 'B', 'qid': 'Q2', 'updated_at': 'old', 'players': [player(i) for i in range(25)]},
            'zz': {'name': 'Descendido', 'players': []},
        }}
        fetched = {
            'a': [player(i) for i in range(10)],        # caída > 30%: conserva lo previo
            'b': RuntimeError('timeout'),               # error de red: conserva lo previo
            'c': [player(i) for i in range(5)],         # < 18 y sin previo: queda afuera
        }
        doc, report = squads.merge_squads(CLUBS, fetched, previous, 'now')
        self.assertEqual(doc['clubs']['a']['updated_at'], 'old')
        self.assertEqual(len(doc['clubs']['a']['players']), 30)
        self.assertEqual(doc['clubs']['b']['updated_at'], 'old')
        self.assertNotIn('c', doc['clubs'])
        self.assertNotIn('zz', doc['clubs'])  # clubes que ya no están en la config se descartan
        self.assertEqual([r['status'] for r in report], ['KEPT', 'KEPT', 'MISSING'])

    def test_merge_publishes_valid_with_metadata(self):
        fetched = {'a': {'players': [player(i) for i in range(22)], 'source': 'https://pt.wikipedia.org/wiki/X',
                         'source_updated': '2026-12-03'}}
        doc, report = squads.merge_squads(CLUBS[:1], fetched, None, 'now')
        self.assertEqual(report[0]['status'], 'OK')
        club = doc['clubs']['a']
        self.assertEqual((club['updated_at'], club['source_updated']), ('now', '2026-12-03'))
        self.assertEqual(club['source'], 'https://pt.wikipedia.org/wiki/X')
        self.assertEqual(len(club['players']), 22)

    def test_write_atomic(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'sub' / 'squads.json'
            squads.write_atomic(path, {'v': 1})
            squads.write_atomic(path, {'v': 'ção'})
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')), {'v': 'ção'})
            self.assertEqual(os.listdir(path.parent), ['squads.json'])  # sin temporales colgados

    def test_write_atomic_failure_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'squads.json'
            squads.write_atomic(path, {'v': 1})
            with self.assertRaises(TypeError):
                squads.write_atomic(path, {'v': object()})
            self.assertEqual(json.loads(path.read_text()), {'v': 1})
            self.assertEqual(os.listdir(d), ['squads.json'])


# Fragmentos con la forma real de las plantillas de la pt.wikipedia (diciembre de 2026).
GENERIC_WIKITEXT = """<includeonly>== Elenco atual ==
[[Ficheiro:Soccerball current event.svg|25px]] <small>Última atualização: 3 de dezembro de 2026.</small>
<!-- SÓ FAÇA MUDANÇAS QUANDO ESTIVER NO SITE OFICIAL -->
{{Elenco atual de futebol
<!---------- Configurações gerais ---------->
|clube_nome     =Clube de Regatas do Flamengo
|clube_ref      =<ref>{{Citar web|url=https://www.flamengo.com.br|título=Elenco}}</ref>
|c1_j1_num      =1
|c1_j1_pos      =G
|c1_j1_nome     =[[Agustín Rossi|Rossi]]
|c1_j2_num      =2
|c1_j2_pos      =LD
|c1_j2_nome     =[[Guillermo Varela|Varela]]
|c2_j1_num      =10
|c2_j1_pos      =M
|c2_j1_nome     =[[Giorgian de Arrascaeta|Arrascaeta]] (capitão)
|c1_j3_num      =3
|c1_j3_pos      =Z
|c1_j3_nome     ={{BRAb}} {{Nowrap|{{Tooltip|Doma|Eduardo Vinicius Domachowski}}}}
|c1_j4_num      =
|c1_j4_pos      =
|c1_j4_nome     =
|c3_j1_num      =21
|c3_j1_pos      =V
|c3_j1_nome     =[[Jorginho (meio-campista)|Jorginho]]
|treinador_nome =''A definir''
}}</includeonly>"""

NAVBOX_WIKITEXT = """{{Navbox
|nome          = Elenco Mirassol FC
|título        = [[Mirassol Futebol Clube|Mirassol]] &ndash; elenco atual
|lista1        = <div>
{{football squad2 player|no=6|name=[[Reinaldo Manoel da Silva|Reinaldo]]}}
{{football squad2 player|no=10|name=[[Francisco Hyun-sol Kim|Chico Kim]]}}
{{Fs player|no=11|nat=BRA|pos=A|name=[[Negueba (futebolista, 1999)|Negueba]]}}
{{football squad manager|name=[[Rafael Guanaes]]}}
</div>
}}"""


class PtWikiParserTests(TestCase):
    def test_generic_template(self):
        ps = ptwiki.parse_squad(GENERIC_WIKITEXT)
        self.assertEqual([p['name'] for p in ps], ['Rossi', 'Varela', 'Doma', 'Arrascaeta', 'Jorginho'])
        rossi = ps[0]
        self.assertEqual((rossi['number'], rossi['position_code'], rossi['position'], rossi['wiki_title']),
                         (1, 'G', 'goleiro', 'Agustín Rossi'))
        doma = ps[2]
        self.assertEqual((doma['wiki_title'], doma['full_name'], doma['nationality_code']),
                         (None, 'Eduardo Vinicius Domachowski', 'BRA'))
        self.assertEqual(ps[4]['wiki_title'], 'Jorginho (meio-campista)')

    def test_row_templates(self):
        ps = ptwiki.parse_squad(NAVBOX_WIKITEXT)
        self.assertEqual([(p['number'], p['name']) for p in ps], [(6, 'Reinaldo'), (10, 'Chico Kim'), (11, 'Negueba')])
        self.assertEqual((ps[2]['position'], ps[2]['nationality_code']), ('atacante', 'BRA'))  # técnico no entra

    def test_parse_name(self):
        self.assertEqual(ptwiki.parse_name('[[Léo Ortiz]]'), ('Léo Ortiz', 'Léo Ortiz'))
        self.assertEqual(ptwiki.parse_name('[[Vitão (futebolista)]]'), ('Vitão', 'Vitão (futebolista)'))
        self.assertEqual(ptwiki.parse_name("\'\'\'Pedro\'\'\' <small>(c)</small>"), ('Pedro', None))
        self.assertEqual(ptwiki.parse_name('{{Nowrap|[[Erick Pulgar|Erick]]}}'), ('Erick', 'Erick Pulgar'))
        self.assertEqual(ptwiki.parse_name(''), (None, None))

    def test_parse_updated(self):
        self.assertEqual(ptwiki.parse_updated('<small>Última atualização: 3 de dezembro de 2026.</small>'),
                         datetime.date(2026, 12, 3))
        self.assertEqual(ptwiki.parse_updated('Ultima atualizacao: 1º de março de 2026'), datetime.date(2026, 3, 1))
        self.assertEqual(ptwiki.parse_updated('Última atualização: 08/12/2025'), datetime.date(2025, 12, 8))
        self.assertIsNone(ptwiki.parse_updated('sem data'))

    def test_squad_template_names_skip_women_youth_and_comments(self):
        article = ("{{Elenco do Clube X|secao=não}}\n{{Elenco feminino do Clube X}}\n{{Elenco Sub-20 Clube X}}\n"
                   "<!-- {{Elenco antigo do Clube X}} -->\n{{Elenco atual de futebol|c1_j1_nome=[[A]]}}")
        self.assertEqual(ptwiki.squad_template_names(article), ['Elenco do Clube X'])

    def test_best_candidate(self):
        old_big = ([1] * 30, datetime.date(2025, 1, 1), 'velha')
        fresh = ([1] * 25, datetime.date(2026, 12, 1), 'nova')
        tiny_fresh = ([1] * 10, datetime.date(2026, 12, 3), 'navbox')
        undated = ([1] * 28, None, 'sem data')
        self.assertEqual(ptwiki.best_candidate([old_big, fresh, tiny_fresh, undated], 18)[2], 'nova')
        self.assertEqual(ptwiki.best_candidate([tiny_fresh, ([1] * 5, None, 'x')], 18)[2], 'navbox')

    def test_fetch_squad_validates_searched_templates(self):
        pages = {
            'Clube do Remo': 'artigo sem elenco',
            'Predefinição:Elenco CD Remo': NAVBOX_WIKITEXT.replace('Mirassol Futebol Clube', 'Clube do Remo'),
            'Predefinição:Elenco Athletic Bilbao': GENERIC_WIKITEXT,  # não menciona o clube: descartada
        }
        with mock.patch('torcedor.ptwiki.page_wikitext', side_effect=lambda t, ua: pages[t]), \
                mock.patch('torcedor.ptwiki.search_templates',
                           return_value=['Predefinição:Elenco Athletic Bilbao', 'Predefinição:Elenco CD Remo']):
            players, updated, source = ptwiki.fetch_squad('Clube do Remo', 'Remo', 'ua')
        self.assertEqual(source, 'Predefinição:Elenco CD Remo')
        self.assertEqual(len(players), 3)

    def test_enrich(self):
        players = ptwiki.parse_squad(GENERIC_WIKITEXT)
        qids = {'Agustín Rossi': 'Q100'}
        rows = [{'p': {'value': 'http://www.wikidata.org/entity/Q100'}, 'dob': {'value': '1995-08-21T00:00:00Z'},
                 'natLabel': {'value': 'Argentina'}, 'image': {'value': 'http://commons.wikimedia.org/x.jpg'},
                 'posLabel': {'value': 'goleiro'}, 'sitelinks': {'value': '30'}}]
        out = ptwiki.enrich(players, qids, rows)
        rossi = out[0]
        self.assertEqual((rossi['qid'], rossi['birth_date'], rossi['nationality'], rossi['sitelinks']),
                         ('Q100', '1995-08-21', 'Argentina', 30))
        self.assertTrue(rossi['image'].startswith('https://'))
        self.assertEqual(rossi['full_name'], 'Agustín Rossi')
        self.assertIsNone(out[1]['qid'])
        self.assertEqual(out[4]['full_name'], 'Jorginho')  # sin la desambiguación


@override_settings(**TEST_SETTINGS)
class UpdateSquadsCommandTests(TestCase):
    def run_cmd(self, path, sizes, *extra):
        clubs = conf.clubs_by_slug()
        titles = {c['qid']: f"Artigo {slug}" for slug, c in clubs.items()}

        def fake_fetch(title, name, ua, min_players):
            self.assertEqual(ua, 'DesafioTorcedor/0.1 (contacto: astunino@gmail.com)')
            slug = title.split(' ', 1)[1]
            n = sizes.get(slug, 25)
            if isinstance(n, Exception):
                raise n
            ps = [{'name': f'{slug} {i}', 'wiki_title': f'{slug} {i}', 'number': i, 'position_code': 'M',
                   'position': 'meio-campista', 'nationality_code': None, 'full_name': None} for i in range(n)]
            return ps, datetime.date(2026, 12, 1), f'Predefinição:Elenco {slug}'

        out = StringIO()
        with mock.patch('torcedor.ptwiki.club_titles', return_value=titles), \
                mock.patch('torcedor.ptwiki.fetch_squad', side_effect=fake_fetch), \
                mock.patch('torcedor.ptwiki.title_qids', return_value={}), \
                mock.patch('torcedor.squads.run_sparql', return_value=[]):
            call_command('update_squads', '--output', str(path), '--pause', '0', *extra, stdout=out)
        return out.getvalue()

    def test_writes_and_keeps_previous_club(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'squads.json'
            out = self.run_cmd(path, {})
            doc = json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(len(doc['clubs']), 20)
            self.assertEqual(doc['clubs']['flamengo']['source_updated'], '2026-12-01')
            self.assertIn('pt.wikipedia.org/wiki/Predefini', doc['clubs']['flamengo']['source'])
            self.assertIn('flamengo', out)
            first_flamengo = doc['clubs']['flamengo']
            out = self.run_cmd(path, {'flamengo': 10, 'remo': OSError('caído')})
            doc = json.loads(path.read_text(encoding='utf-8'))
            self.assertEqual(doc['clubs']['flamengo'], first_flamengo)
            self.assertEqual(len(doc['clubs']['remo']['players']), 25)
            self.assertRegex(out, r'flamengo\s+KEPT')
            self.assertRegex(out, r'remo\s+KEPT')

    def test_all_fail_does_not_write(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'squads.json'
            with self.assertRaises(CommandError):
                self.run_cmd(path, {slug: 3 for slug in conf.clubs_by_slug()})
            self.assertFalse(path.exists())

    def test_dry_run_and_single_club(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'squads.json'
            out = self.run_cmd(path, {}, '--dry-run', '--club', 'santos')
            self.assertFalse(path.exists())
            self.assertIn('santos', out)
            self.assertNotIn('palmeiras', out)

    def test_purges_old_submissions(self):
        old = ResultSubmission.objects.create(install_hash='x' * 64, date=TODAY, game='quem-e')
        ResultSubmission.objects.filter(pk=old.pk).update(created_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.timezone.utc))
        ResultSubmission.objects.create(install_hash='y' * 64, date=TODAY, game='quem-e')
        with tempfile.TemporaryDirectory() as d:
            self.run_cmd(Path(d) / 'squads.json', {})
        self.assertEqual(list(ResultSubmission.objects.values_list('install_hash', flat=True)), ['y' * 64])
