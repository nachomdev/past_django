"""Tests del servidor MCP de Vivir: lógica de las tools, consentimiento OAuth y el flujo
completo (registro → autorización → token → tools) contra la app ASGI."""
import base64
import hashlib
import logging
import secrets
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from .models import McpAccessLog, McpAuthCode, McpToken, VivirBodyWeight, VivirFood, VivirMeal, VivirPlan, VivirSession
from .vivir_mcp import services
from .vivir_mcp.common import load_authorize_request, sign_authorize_request

STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}
BASE = 'http://localhost'
MON = date(2026, 11, 30)  # lunes: rutina sugerida Gym A
QUIET_LOGGERS = ('pastapp.mcp', 'httpx', 'mcp')


def setUpModule():
    for name in QUIET_LOGGERS:
        logging.getLogger(name).disabled = True


def tearDownModule():
    for name in QUIET_LOGGERS:
        logging.getLogger(name).disabled = False


class VivirServicesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='ana')
        VivirBodyWeight.objects.create(user=self.user, date=date(2026, 11, 1), weight_kg=80)

    def test_workout_on_empty_day_keeps_only_what_was_done(self):
        out = services.log_workout(self.user, name='bici', date='2026-11-30', minutes=30, km=12)
        s = VivirSession.objects.get(user=self.user, date=MON)
        self.assertTrue(s.done)
        self.assertEqual([i['name'] for i in s.items], ['Bici'])  # nombre del catálogo
        self.assertEqual((s.items[0]['met'], s.items[0]['km'], s.minutes), (6.8, 12, 30))  # 24 km/h en la bici fija
        self.assertEqual(out['item']['kcal'], 244)  # (6,8 − 1) × 3,5 × 80 / 200 × 30
        self.assertEqual(out['status'], 'agregado')

    def test_workout_updates_same_item_and_keeps_manual_kcal(self):
        services.log_workout(self.user, name='Bici', date=MON, minutes=30)
        out = services.log_workout(self.user, name='Bici', date=MON, minutes=35, kcal=250, rpm=80)
        s = VivirSession.objects.get(user=self.user, date=MON)
        self.assertEqual(len(s.items), 1)
        self.assertEqual((s.items[0]['minutes'], s.items[0]['kcal'], s.items[0]['rpm']), (35, 250, 80))
        self.assertEqual((out['status'], out['item']['kcal'], out['item']['kcal_manual']), ('actualizado', 250, True))

    def test_workout_sets_give_minutes_and_join_routine_when_day_was_done(self):
        VivirSession.objects.create(user=self.user, date=MON, done=True)  # marcada en la app, sin ítems propios
        sets = [{'reps': 12, 'kg': 20}, {'reps': 10, 'kg': 22}, {'reps': 8, 'kg': 25}]
        services.log_workout(self.user, name='Bíceps', date=MON, sets=sets)
        items = VivirSession.objects.get(user=self.user, date=MON).items
        self.assertEqual(len(items), 5)  # Gym A completa
        biceps = next(i for i in items if i['name'] == 'Bíceps')
        self.assertEqual(biceps['set_list'], [{'reps': 12, 'kg': 20.0}, {'reps': 10, 'kg': 22.0}, {'reps': 8, 'kg': 25.0}])
        self.assertEqual(biceps['minutes'], round(30 * biceps['per_rep']))

    def test_workout_new_exercise_and_validation(self):
        out = services.log_workout(self.user, name='Natación', date=MON, minutes=40, met=8)
        self.assertEqual((out['item']['mode'], out['item']['met']), ('free', 8.0))
        with self.assertRaises(services.VivirError):
            services.log_workout(self.user, name='Yoga', date=MON)  # sin minutos
        with self.assertRaises(services.VivirError):
            services.log_workout(self.user, name='Bici', date='30/11/2026', minutes=10)

    def test_workout_effort_follows_load_and_minutes_only_counts_as_done(self):
        light = services.log_workout(self.user, name='Sentadilla con disco al pecho', date=MON, sets=[{'reps': 15, 'kg': 5}] * 3)
        self.assertEqual(light['item']['met'], 3.8)
        heavy = services.log_workout(self.user, name='Sentadilla con disco al pecho', date=MON, sets=[{'reps': 10, 'kg': 20}] * 3)
        self.assertEqual(heavy['item']['met'], 5.0)
        services.log_workout(self.user, name='Plancha', date=MON, minutes=2)
        plank = next(it for it in VivirSession.objects.get(user=self.user, date=MON).items if it['name'] == 'Plancha')
        self.assertIs(plank['done'], True)

    def test_meal_uses_known_food_and_saves_new_ones(self):
        out = services.log_meal(self.user, description='empanada', portions=2, meal_type='cena', date=MON)
        self.assertEqual((out['meal']['kcal'], out['meal']['protein'], out['meal']['kcal_source']), (560, True, 'lista'))
        services.log_meal(self.user, description='Tarta de zapallitos', kcal=320, protein=True, meal_type='almuerzo', date=MON)
        food = VivirFood.objects.get(user=self.user)
        self.assertEqual((food.name, food.kcal, food.protein), ('Tarta de zapallitos', 320, True))
        again = services.log_meal(self.user, description='tarta de zapallitos', meal_type='cena', date=MON)
        self.assertEqual(again['meal']['kcal'], 320)
        self.assertEqual(VivirFood.objects.filter(user=self.user).count(), 1)
        with self.assertRaises(services.VivirError):
            services.log_meal(self.user, description='Algo', meal_type='brunch')

    def test_update_meal_changes_only_what_is_given(self):
        meal = services.log_meal(self.user, description='Milanesa', kcal=300, portions=2, meal_type='almuerzo', date=MON)['meal']
        out = services.update_meal(self.user, meal_id=meal['id'], portions=1)
        self.assertEqual((out['before']['kcal'], out['meal']['kcal']), (600, 300))  # recalcula con 300 por porción
        out = services.update_meal(self.user, meal_id=meal['id'], description='Milanesa con puré', kcal=520, protein=True)
        self.assertEqual((out['meal']['description'], out['meal']['kcal'], out['meal']['protein'], out['meal']['meal_type']),
                         ('Milanesa con puré', 520, True, 'almuerzo'))
        self.assertEqual(VivirFood.objects.get(user=self.user, name='Milanesa con puré').kcal, 520)
        out = services.update_meal(self.user, meal_id=meal['id'], date='2026-11-29', meal_type='cena')
        self.assertEqual(out['day_eaten_kcal'], {'2026-11-29': 520, MON.isoformat(): 0})
        with self.assertRaises(services.VivirError):
            services.update_meal(self.user, meal_id=meal['id'])  # nada para cambiar
        other = User.objects.create_user(username='otro')
        with self.assertRaises(services.VivirError):
            services.update_meal(other, meal_id=meal['id'], kcal=1)  # comida de otro usuario

    def test_custom_routine_in_get_day(self):
        from .models import VivirRoutine
        r = VivirRoutine.objects.create(user=self.user, name='Brazos', kind='gym', items=[{'ex': 'Bíceps'}])
        VivirSession.objects.create(user=self.user, date=MON, routine=f'u{r.id}')
        day = services.get_day(self.user, MON)
        self.assertEqual(day['routine']['name'], 'Brazos')
        r.delete()
        self.assertEqual(services.get_day(self.user, MON)['routine']['name'], 'Rutina borrada')

    def test_weight_reports_changes(self):
        services.log_weight(self.user, weight_kg=79.4, date='2026-11-20')
        out = services.log_weight(self.user, weight_kg='78,9', date=MON)
        self.assertEqual(out['weight_kg'], 78.9)
        self.assertEqual(out['change_since_previous'], {'kg': -0.5, 'previous_date': '2026-11-20'})
        self.assertEqual(out['change_since_first'], {'kg': -1.1, 'first_date': '2026-11-01'})
        self.assertEqual(services.log_weight(self.user, weight_kg=79, date=MON)['status'], 'reemplazado')
        with self.assertRaises(services.VivirError):
            services.log_weight(self.user, weight_kg=10)

    def test_get_day_balance(self):
        VivirPlan.objects.create(user=self.user, sex='M', birth_year=1990, height_cm=180)
        services.log_workout(self.user, name='Bici', date=MON, minutes=30, kcal=250)
        for desc, kcal in (('Desayuno', 400), ('Almuerzo', 800), ('Cena', 700)):
            services.log_meal(self.user, description=desc, kcal=kcal, meal_type='snack', date=MON)
        day = services.get_day(self.user, '2026-11-30')
        bmr = 10 * 80 + 6.25 * 180 - 5 * 36 + 5
        self.assertEqual(day['routine']['key'], 'gym_a')
        self.assertEqual(day['balance']['base_burn_kcal'], round(bmr * 1.2))
        self.assertEqual(day['balance']['difference_kcal'], 1900 - round(bmr * 1.2) - 250)
        self.assertNotIn('note', day['balance'])
        empty = services.get_day(self.user, '2026-12-01')
        self.assertFalse(empty['training']['done'])
        self.assertEqual(len(empty['training']['items']), 2)  # rutina sugerida del martes
        self.assertIn('note', empty['balance'])

    def test_get_range_totals_and_limit(self):
        services.log_workout(self.user, name='Bici', date=MON, minutes=30, kcal=250)
        services.log_weight(self.user, weight_kg=79, date=MON)
        services.log_weight(self.user, weight_kg=78.5, date='2026-12-03')
        out = services.get_range(self.user, '2026-12-06', '2026-11-30')  # se ordena solo
        self.assertEqual((out['start'], out['end'], out['summary']['days']), ('2026-11-30', '2026-12-06', 7))
        self.assertEqual((out['summary']['days_trained'], out['summary']['training_kcal']), (1, 250))
        self.assertEqual(out['summary']['weight']['change_kg'], -0.5)
        self.assertEqual(out['days'][0]['logged_items'], ['Bici'])
        with self.assertRaises(services.VivirError):
            services.get_range(self.user, '2026-01-01', '2026-12-31')


@override_settings(STORAGES=STORAGES, MCP_BASE_URL=BASE)
class McpConsentTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='ana')
        self.req = sign_authorize_request({
            'client_id': 'c1', 'client_name': 'Claude', 'redirect_uri': 'https://claude.ai/api/mcp/auth_callback',
            'explicit': True, 'code_challenge': 'x' * 43, 'state': 'st', 'scopes': ['vivir'], 'resource': f'{BASE}/mcp',
        })
        self.url = reverse('vivir_mcp_authorize')

    def test_requires_login_and_shows_consent(self):
        res = self.client.get(self.url, {'req': self.req})
        self.assertEqual(res.status_code, 302)
        self.assertIn(reverse('flexiones_login'), res['Location'])
        self.client.force_login(self.user)
        res = self.client.get(self.url, {'req': self.req})
        self.assertContains(res, '¿Conectar Claude?')
        self.assertContains(self.client.get(self.url, {'req': 'roto'}), 'venció', status_code=400)

    def test_allow_creates_code_and_deny_returns_error(self):
        self.client.force_login(self.user)
        res = self.client.post(self.url, {'req': self.req, 'action': 'allow'})
        loc = urlsplit(res['Location'])
        q = parse_qs(loc.query)
        self.assertEqual((loc.netloc, q['state']), ('claude.ai', ['st']))
        code = McpAuthCode.objects.get()
        self.assertEqual(code.user, self.user)
        self.assertEqual(code.code_hash, hashlib.sha256(q['code'][0].encode()).hexdigest())
        res = self.client.post(self.url, {'req': self.req, 'action': 'deny'})
        self.assertEqual(parse_qs(urlsplit(res['Location']).query)['error'], ['access_denied'])
        self.assertEqual(list(McpAccessLog.objects.order_by('id').values_list('event', 'ok')), [('consent', True), ('denied', False)])

    @override_settings(ALLOWED_HOSTS=['basurero.com.ar'])
    def test_consent_post_accepts_https_origin_behind_proxy(self):
        # Producción: el navegador manda Origin https://basurero.com.ar pero Django ve http.
        from django.test import Client
        client = Client(enforce_csrf_checks=True, HTTP_HOST='basurero.com.ar')
        client.force_login(self.user)
        page = client.get(self.url, {'req': self.req})
        token = page.cookies['csrftoken'].value
        res = client.post(self.url, {'req': self.req, 'action': 'allow', 'csrfmiddlewaretoken': token},
                          HTTP_ORIGIN='https://basurero.com.ar')
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res['Location'].startswith('https://claude.ai/'))

    def test_signed_request_cannot_be_tampered(self):
        self.assertIsNone(load_authorize_request(self.req[:-2] + 'xx'))


@override_settings(STORAGES=STORAGES, MCP_BASE_URL=BASE, ALLOWED_HOSTS=['localhost', 'testserver'])
class McpEndToEndTests(TransactionTestCase):
    """Flujo como el de claude.ai: registro dinámico, PKCE, consentimiento, token, tools."""

    def setUp(self):
        from starlette.testclient import TestClient
        from .vivir_mcp.server import build_app
        self.user = User.objects.create_user(username='ana')
        VivirBodyWeight.objects.create(user=self.user, date=date(2026, 11, 1), weight_kg=80)
        self.http = TestClient(build_app(), base_url=BASE)
        self.http.__enter__()  # lifespan: arranca el session manager

    def tearDown(self):
        self.http.__exit__(None, None, None)

    def connect(self):
        redirect_uri = 'https://claude.ai/api/mcp/auth_callback'
        meta = self.http.get('/.well-known/oauth-protected-resource/mcp').json()
        self.assertEqual(meta['resource'], f'{BASE}/mcp')
        as_meta = self.http.get('/.well-known/oauth-authorization-server').json()
        self.assertEqual(as_meta['registration_endpoint'], f'{BASE}/register')
        client = self.http.post('/register', json={'client_name': 'Claude', 'redirect_uris': [redirect_uri],
                                                   'token_endpoint_auth_method': 'none',
                                                   'grant_types': ['authorization_code', 'refresh_token']}).json()
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        res = self.http.get('/authorize', params={
            'response_type': 'code', 'client_id': client['client_id'], 'redirect_uri': redirect_uri,
            'code_challenge': challenge, 'code_challenge_method': 'S256', 'state': 'abc', 'resource': f'{BASE}/mcp',
        }, follow_redirects=False)
        consent = urlsplit(res.headers['location'])
        self.assertEqual(consent.path, '/vivir/mcp/autorizar')
        self.client.force_login(self.user)  # la pantalla de consentimiento es Django
        res = self.client.post(consent.path, {'req': parse_qs(consent.query)['req'][0], 'action': 'allow'})
        code = parse_qs(urlsplit(res['Location']).query)['code'][0]
        tokens = self.http.post('/token', data={
            'grant_type': 'authorization_code', 'code': code, 'redirect_uri': redirect_uri,
            'client_id': client['client_id'], 'code_verifier': verifier, 'resource': f'{BASE}/mcp',
        }).json()
        self.assertEqual(tokens['token_type'], 'Bearer')
        # el código es de un solo uso
        again = self.http.post('/token', data={'grant_type': 'authorization_code', 'code': code, 'redirect_uri': redirect_uri,
                                               'client_id': client['client_id'], 'code_verifier': verifier})
        self.assertEqual(again.status_code, 400)
        return client, tokens

    def rpc(self, token, method, params=None, rid=1):
        res = self.http.post('/mcp', json={'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params or {}},
                             headers={'Authorization': f'Bearer {token}', 'Accept': 'application/json, text/event-stream',
                                      'MCP-Protocol-Version': '2025-06-18'})
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()

    def call(self, token, tool, args):
        out = self.rpc(token, 'tools/call', {'name': tool, 'arguments': args}, rid=2)['result']
        self.assertFalse(out.get('isError'), out)
        return out['structuredContent']

    def test_full_flow(self):
        unauth = self.http.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        self.assertEqual(unauth.status_code, 401)
        self.assertIn('resource_metadata=', unauth.headers['www-authenticate'])

        client, tokens = self.connect()
        token = tokens['access_token']
        init = self.rpc(token, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                              'clientInfo': {'name': 'test', 'version': '1'}})
        self.assertEqual(init['result']['serverInfo']['name'], 'vivir')
        names = {t['name'] for t in self.rpc(token, 'tools/list')['result']['tools']}
        self.assertEqual(names, {'log_workout', 'log_meal', 'update_meal', 'log_weight', 'get_day', 'get_range'})

        self.call(token, 'log_workout', {'ejercicio': 'Bici', 'minutos': 30, 'km': 12, 'kcal': 250, 'fecha': '2026-11-30'})
        self.call(token, 'log_meal', {'descripcion': 'Milanesa de pollo', 'tipo': 'almuerzo', 'fecha': '2026-11-30'})
        self.call(token, 'log_weight', {'peso_kg': 79.5, 'fecha': '2026-11-30'})
        day = self.call(token, 'get_day', {'fecha': '2026-11-30'})
        self.assertEqual((day['training']['kcal'], day['balance']['eaten_kcal'], day['body_weight']['kg']), (250, 300, 79.5))
        rng = self.call(token, 'get_range', {'desde': '2026-11-30', 'hasta': '2026-12-06'})
        self.assertEqual(rng['summary']['days_trained'], 1)

        bad = self.rpc(token, 'tools/call', {'name': 'log_weight', 'arguments': {'peso_kg': 79, 'fecha': 'mañana'}}, rid=3)['result']
        self.assertTrue(bad['isError'])

        # accesos registrados
        tools = McpAccessLog.objects.filter(event='tool')
        self.assertEqual(tools.count(), 6)
        self.assertEqual(tools.filter(ok=False).get().tool, 'log_weight')
        self.assertTrue(all(t.user_id == self.user.id and t.client_id == client['client_id'] for t in tools))
        events = set(McpAccessLog.objects.values_list('event', flat=True))
        self.assertTrue({'register', 'authorize', 'consent', 'token', 'tool', 'rejected'} <= events)
        self.assertFalse(McpAccessLog.objects.filter(event__in=['register', 'authorize', 'token'], ip=None).exists())

        # refresco rotativo: el refresh viejo deja de servir y el access viejo también
        new = self.http.post('/token', data={'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token'],
                                             'client_id': client['client_id']}).json()
        self.assertIn('access_token', new)
        old = self.http.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
                             headers={'Authorization': f'Bearer {token}', 'Accept': 'application/json, text/event-stream'})
        self.assertEqual(old.status_code, 401)
        self.assertEqual(self.rpc(new['access_token'], 'tools/list')['result']['tools'][0]['name'] in names, True)
        reused = self.http.post('/token', data={'grant_type': 'refresh_token', 'refresh_token': tokens['refresh_token'],
                                                'client_id': client['client_id']})
        self.assertEqual(reused.status_code, 400)
        # los tokens se guardan hasheados
        self.assertFalse(McpToken.objects.filter(token_hash=new['access_token']).exists())

    def test_wrong_host_is_rejected(self):
        _, tokens = self.connect()
        res = self.http.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
                             headers={'Authorization': f'Bearer {tokens["access_token"]}', 'Host': 'evil.example',
                                      'Accept': 'application/json, text/event-stream'})
        self.assertEqual(res.status_code, 421)
