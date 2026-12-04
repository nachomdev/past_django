"""Lógica de Vivir para las tools del servidor MCP: registrar entrenamientos, comidas y
peso, y armar resúmenes por día o por rango. Todo es sincrónico (ORM de Django); el
servidor lo llama con sync_to_async.

Las calorías siguen las mismas reglas que vivir.js:
- ejercicio: (MET − 1) × 3,5 × kg / 200 × minutos, o las kcal cargadas a mano en el ítem;
- gasto base: Mifflin-St Jeor × 1,2 con perfil completo, si no 26 kcal por kg;
- kg = último peso registrado hasta esa fecha (o el primero, o 70 si no hay ninguno).
"""
import re
from datetime import date as date_cls, datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from ..models import VivirBodyWeight, VivirExercise, VivirFood, VivirMeal, VivirPlan, VivirSession
from ..views import (
    VIVIR_DELETED_ROUTINE, VIVIR_EXERCISES, VIVIR_FOOD_NAMES, VIVIR_FOODS, VIVIR_MEAL_TYPES,
    VIVIR_WEEK_PLAN, _clean_items, met_for_load, vivir_routine_for,
)

DEFAULT_BODY_WEIGHT = 70
BASE_KCAL_PER_KG = 26
ACTIVITY_FACTOR = 1.2
DEFAULT_MIN_PER_REP = 0.25
MIN_MEALS_FOR_BALANCE = 3
MAX_RANGE_DAYS = 93
DEFAULT_MET = {'reps': 3.5, 'cardio': 6.0, 'free': 4.0}
WEEKDAYS = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo']


class VivirError(ValueError):
    """Dato inválido: el mensaje se devuelve tal cual al cliente MCP."""


# ---------- fechas ----------

def local_now():
    """Hora local del usuario (settings.VIVIR_TIME_ZONE; el servidor corre en UTC)."""
    return timezone.now().astimezone(ZoneInfo(getattr(settings, 'VIVIR_TIME_ZONE', 'UTC')))


def parse_date(value):
    """'YYYY-MM-DD', 'hoy', 'ayer' o vacío (= hoy, en la zona horaria del usuario)."""
    if isinstance(value, date_cls):
        return value
    text = str(value or '').strip().lower()
    today = local_now().date()
    if text in ('', 'hoy', 'today'):
        return today
    if text in ('ayer', 'yesterday'):
        return today - timedelta(days=1)
    try:
        return datetime.strptime(text, '%Y-%m-%d').date()
    except ValueError:
        raise VivirError(f'Fecha inválida: {value!r}. Usá el formato AAAA-MM-DD.') from None


def _number(value, cast, lo, hi, label):
    if value is None or value == '':
        return None
    try:
        num = cast(str(value).replace(',', '.')) if cast is not int else int(float(str(value).replace(',', '.')))
    except (TypeError, ValueError):
        raise VivirError(f'{label} inválido: {value!r}') from None
    if not lo <= num <= hi:
        raise VivirError(f'{label} fuera de rango ({lo} a {hi}): {value}')
    return num


# ---------- catálogo, rutinas y calorías ----------

def _catalog(user):
    own = [{'name': e.name, 'met': float(e.met), 'minutes': e.minutes, 'volume': e.volume, 'mode': e.mode}
           for e in VivirExercise.objects.filter(user=user)]
    return own + VIVIR_EXERCISES


def _find_exercise(user, name):
    key = name.strip().lower()
    return next((e for e in _catalog(user) if e['name'].lower() == key), None)


def _parse_volume(volume):
    m = re.search(r'(\d+)\s*[×x]\s*(\d+)', volume or '')
    return (int(m.group(1)), int(m.group(2))) if m else None


def _make_item(ex, volume=None, notes=''):
    """Ítem del día a partir de un ejercicio del catálogo (como makeItem en vivir.js)."""
    mode = ex.get('mode') or 'free'
    volume = volume if volume is not None else ex.get('volume', '')
    item = {'name': ex['name'], 'volume': volume or '', 'notes': notes or '', 'met': ex['met'],
            'minutes': ex['minutes'], 'mode': mode}
    if mode == 'reps':
        sets, reps = _parse_volume(volume) or (3, 10)
        item['per_rep'] = round(ex['minutes'] / (sets * reps), 3) or DEFAULT_MIN_PER_REP
    return item


def routine_key(session, day):
    return (session.routine if session and session.routine else '') or VIVIR_WEEK_PLAN[day.weekday()]


def routine_info(user, key):
    """Rutina fija o propia; una propia borrada queda como 'Rutina borrada' sin ítems."""
    return vivir_routine_for(user, key) or {'key': key, **VIVIR_DELETED_ROUTINE}


def routine_items(user, key):
    items = []
    for it in routine_info(user, key)['items']:
        ex = _find_exercise(user, it['ex']) or {'name': it['ex'], 'met': 3, 'minutes': 10, 'volume': ''}
        items.append(_make_item(ex, it.get('volume') or ex.get('volume', ''), it.get('notes', '')))
    return items


def day_items(user, session, day):
    """Ítems del día: los editados o, si no hay, los de la rutina (elegida o sugerida)."""
    if session and session.items is not None:
        return session.items
    return routine_items(user, routine_key(session, day))


def met_for_speed(name, kmh):
    """Esfuerzo según la velocidad (igual que vivir.js). La bici es la fija del gym."""
    if re.search(r'bici', name, re.I):
        return 3.5 if kmh < 15 else 5 if kmh < 20 else 6.8 if kmh < 25 else 8.8 if kmh < 30 else 11
    if re.search(r'camin|corr|trot', name, re.I):
        return 2.8 if kmh < 4 else 3.5 if kmh < 5.5 else 5 if kmh < 6.5 else 7 if kmh < 8 else 9.8 if kmh < 10 else 11.5
    return None


def body_weight(user, day):
    """(kg, fecha del registro) vigente en una fecha; (70, None) si no hay registros."""
    qs = VivirBodyWeight.objects.filter(user=user)
    entry = qs.filter(date__lte=day).order_by('-date').first() or qs.order_by('date').first()
    return (float(entry.weight_kg), entry.date) if entry else (DEFAULT_BODY_WEIGHT, None)


def item_kcal(item, kg):
    if item.get('kcal') is not None:
        return float(item['kcal'])
    return max(float(item.get('met') or 0) - 1, 0) * 3.5 * kg / 200 * float(item.get('minutes') or 0)


def base_burn(user, day, kg):
    plan = VivirPlan.objects.filter(user=user).first()
    if plan and plan.sex and plan.birth_year and plan.height_cm:
        age = day.year - plan.birth_year
        bmr = 10 * kg + 6.25 * plan.height_cm - 5 * age + (5 if plan.sex == 'M' else -161)
        return round(bmr * ACTIVITY_FACTOR), 'Mifflin-St Jeor × 1,2'
    return round(kg * BASE_KCAL_PER_KG), f'{BASE_KCAL_PER_KG} kcal por kg (completá el perfil para afinarlo)'


# ---------- registrar ----------

def log_workout(user, *, name, date=None, minutes=None, sets=None, km=None, steps=None, rpm=None,
                kcal=None, met=None, notes=None, done=True):
    """Anota un ejercicio en la sesión del día. Si ya hay un ítem con ese nombre lo actualiza;
    si no, lo agrega. Un día sin nada anotado arranca solo con este ejercicio (lo que se hizo
    de verdad, no la rutina sugerida)."""
    name = str(name or '').strip()[:100]
    if not name:
        raise VivirError('Falta el nombre del ejercicio.')
    day = parse_date(date)
    minutes = _number(minutes, float, 0, 600, 'Minutos')
    km = _number(km, float, 0, 500, 'Km')
    steps = _number(steps, int, 0, 200000, 'Pasos')
    rpm = _number(rpm, int, 0, 300, 'RPM')
    kcal = _number(kcal, int, 0, 5000, 'Calorías')
    met = _number(met, float, 1, 20, 'MET')

    set_list = []
    for st in sets or []:
        if not isinstance(st, dict):
            raise VivirError('Cada serie va como {"reps": 10, "kg": 20}.')
        reps = _number(st.get('reps'), int, 0, 500, 'Reps')
        kg = _number(st.get('kg'), float, 0, 1000, 'Kg')
        if reps is not None or kg is not None:
            set_list.append({k: v for k, v in (('reps', reps), ('kg', kg)) if v is not None})

    ex = _find_exercise(user, name)
    if ex:
        item = _make_item(ex)
    else:
        mode = 'reps' if set_list else 'cardio' if (km or steps or rpm) else 'free'
        item = {'name': name, 'volume': '', 'notes': '', 'met': met or DEFAULT_MET[mode],
                'minutes': 0, 'mode': mode}
        if mode == 'reps':
            item['per_rep'] = DEFAULT_MIN_PER_REP
    if met:
        item['met'] = met
    if notes:
        item['notes'] = str(notes).strip()[:255]

    if set_list:
        item['mode'] = 'reps'
        item['set_list'] = set_list
        if ex and not met:
            item['met'] = met_for_load(ex, set_list) or item['met']
        item.setdefault('per_rep', DEFAULT_MIN_PER_REP)
        if minutes is None:
            total_reps = sum(s.get('reps') or 0 for s in set_list)
            if total_reps:
                minutes = max(1, round(total_reps * item['per_rep']))
    if km is not None or steps is not None or rpm is not None:
        item['mode'] = 'cardio'
        for key, val in (('km', km), ('steps', steps), ('rpm', rpm)):
            if val is not None:
                item[key] = val
    if minutes is not None:
        item['minutes'] = round(minutes)
    if not item['minutes']:
        raise VivirError('Indicá los minutos (o las series con sus repeticiones).')
    if km and not met:
        item['met'] = met_for_speed(name, km / (item['minutes'] / 60)) or item['met']
    if kcal is not None:
        item['kcal'] = kcal
    if item['mode'] != 'reps':
        item['done'] = True  # anotado: cuenta como hecho aunque sean los minutos de siempre

    session, _ = VivirSession.objects.get_or_create(user=user, date=day)
    if session.items is not None:
        items = list(session.items)
    elif session.done:
        items = routine_items(user, routine_key(session, day))  # ya marcada como hecha: se suma a la rutina
    else:
        items = []
    idx = next((i for i, it in enumerate(items) if it.get('name', '').lower() == item['name'].lower()), None)
    if idx is None:
        items.append(item)
        action = 'agregado'
    else:
        kept = {k: items[idx][k] for k in ('volume', 'notes') if items[idx].get(k) and not item.get(k)}
        items[idx] = {**item, **kept}
        action = 'actualizado'
    session.items = _clean_items(items)
    if done:
        session.done = True
    session.minutes = round(sum(it.get('minutes') or 0 for it in session.items))
    session.save()

    kg, _ = body_weight(user, day)
    saved = next(it for it in session.items if it['name'].lower() == item['name'].lower())
    return {
        'status': action,
        'date': day.isoformat(),
        'item': _item_out(saved, kg),
        'day_training': {'done': session.done, 'minutes': session.minutes,
                         'kcal': round(sum(item_kcal(it, kg) for it in session.items))},
    }


def log_meal(user, *, description, kcal=None, protein=None, meal_type=None, portions=1, date=None):
    """Registra una comida. kcal = por porción (se guarda el total). Si no se indican kcal o
    proteína y la comida es conocida (sugeridas o propias), se usan las guardadas."""
    description = str(description or '').strip()[:200]
    if not description:
        raise VivirError('Falta qué se comió (description).')
    day = parse_date(date)
    if meal_type in (None, ''):
        hour = local_now().hour
        meal_type = 'desayuno' if hour < 11 else 'almuerzo' if hour < 15 else 'merienda' if hour < 19 else 'cena'
    meal_type = _meal_type(meal_type)
    kcal = _number(kcal, int, 0, 10000, 'Calorías')
    portions = _portions(portions)

    known = next((f for f in VIVIR_FOODS if f['name'].lower() == description.lower()), None)
    own = VivirFood.objects.filter(user=user, name__iexact=description).first()
    source = known or ({'kcal': own.kcal, 'protein': own.protein} if own else None)
    kcal_from_list = kcal is None and source is not None and source['kcal'] is not None
    if kcal is None and source:
        kcal = source['kcal']
    if protein is None:
        protein = bool(source['protein']) if source else False

    meal = VivirMeal.objects.create(
        user=user, date=day, meal_type=meal_type, description=description,
        kcal=round(kcal * portions) if kcal is not None else None,
        portions=portions, protein=bool(protein),
    )
    if description.lower() not in VIVIR_FOOD_NAMES:  # comida nueva: queda en la lista del usuario
        food = own or VivirFood(user=user, name=description)
        if kcal is not None:
            food.kcal = kcal
        food.protein = bool(protein)
        food.save()
    out = _meal_out(meal)
    out['kcal_source'] = 'lista' if kcal_from_list else 'indicada' if kcal is not None else 'sin dato'
    return {'status': 'registrada', 'date': day.isoformat(), 'meal': out,
            'day_eaten_kcal': sum(m.kcal or 0 for m in VivirMeal.objects.filter(user=user, date=day))}


def _portions(value):
    try:
        portions = Decimal(str(1 if value in (None, '') else value).replace(',', '.'))
    except InvalidOperation:
        raise VivirError(f'Porciones inválidas: {value!r}') from None
    if not portions.is_finite() or not Decimal('0.25') <= portions <= 20:
        raise VivirError('Porciones inválidas (0,25 a 20).')
    return portions.quantize(Decimal('0.01'))


def _meal_type(value):
    meal_type = str(value).strip().lower()
    if meal_type == 'colación':
        meal_type = 'snack'
    if meal_type not in VIVIR_MEAL_TYPES:
        raise VivirError(f'Tipo de comida inválido: {meal_type}. Opciones: {", ".join(VIVIR_MEAL_TYPES)}.')
    return meal_type


def update_meal(user, *, meal_id, description=None, kcal=None, protein=None, meal_type=None, portions=None, date=None):
    """Corrige una comida ya anotada (id de get_day / get_range): qué se comió, kcal por porción,
    proteína, porciones, tipo o fecha. Lo que no se indica queda igual; si cambian las porciones
    sin kcal nuevas, el total se recalcula con las kcal por porción que tenía."""
    meal = VivirMeal.objects.filter(user=user, id=meal_id).first()
    if meal is None:
        raise VivirError(f'No hay ninguna comida con id {meal_id}. Los id salen de get_day o get_range.')
    if all(v is None for v in (description, kcal, protein, meal_type, portions, date)):
        raise VivirError('Indicá qué cambiar (descripción, kcal, proteína, porciones, tipo o fecha).')
    before = _meal_out(meal)
    before['date'] = meal.date.isoformat()
    old_day = meal.date

    if description is not None:
        description = str(description).strip()[:200]
        if not description:
            raise VivirError('La descripción no puede quedar vacía.')
        meal.description = description
    if meal_type is not None:
        meal.meal_type = _meal_type(meal_type)
    if date is not None:
        meal.date = parse_date(date)
    kcal = _number(kcal, int, 0, 10000, 'Calorías')
    old_portions = meal.portions
    if portions is not None:
        meal.portions = _portions(portions)
    per_portion = kcal if kcal is not None else (meal.kcal / old_portions if meal.kcal is not None else None)
    if per_portion is not None:
        meal.kcal = round(per_portion * meal.portions)
    if protein is not None:
        meal.protein = bool(protein)
    meal.save()

    # Como al anotar: una comida que no está en las sugeridas queda en la lista con sus datos nuevos.
    if (description is not None or kcal is not None or protein is not None) and meal.description.lower() not in VIVIR_FOOD_NAMES:
        food = VivirFood.objects.filter(user=user, name__iexact=meal.description).first() or VivirFood(user=user, name=meal.description)
        if per_portion is not None:
            food.kcal = round(per_portion)
        food.protein = meal.protein
        food.save()

    after = _meal_out(meal)
    after['date'] = meal.date.isoformat()
    days = sorted({old_day, meal.date})
    return {'status': 'modificada', 'before': before, 'meal': after,
            'day_eaten_kcal': {d.isoformat(): sum(m.kcal or 0 for m in VivirMeal.objects.filter(user=user, date=d)) for d in days}}


def log_weight(user, *, weight_kg, date=None, notes=''):
    """Registra el peso corporal de una fecha (si ya había uno ese día, lo reemplaza)."""
    day = parse_date(date)
    try:
        kg = Decimal(str(weight_kg).replace(',', '.'))
    except InvalidOperation:
        raise VivirError(f'Peso inválido: {weight_kg!r}') from None
    if not kg.is_finite() or not 25 <= kg <= 400:
        raise VivirError('Peso inválido (25 a 400 kg).')
    prev = VivirBodyWeight.objects.filter(user=user, date__lt=day).order_by('-date').first()
    first = VivirBodyWeight.objects.filter(user=user).order_by('date').first()
    entry, created = VivirBodyWeight.objects.update_or_create(
        user=user, date=day,
        defaults={'weight_kg': kg.quantize(Decimal('0.1')), 'notes': str(notes or '').strip()[:255]},
    )
    out = {'status': 'registrado' if created else 'reemplazado', 'date': day.isoformat(),
           'weight_kg': float(entry.weight_kg)}
    if prev:
        out['change_since_previous'] = {'kg': round(float(entry.weight_kg - prev.weight_kg), 1), 'previous_date': prev.date.isoformat()}
    if first and first.date < day:
        out['change_since_first'] = {'kg': round(float(entry.weight_kg - first.weight_kg), 1), 'first_date': first.date.isoformat()}
    return out


# ---------- consultar ----------

def _item_out(it, kg):
    out = {'name': it['name'], 'mode': it.get('mode', 'free'), 'minutes': it.get('minutes', 0),
           'kcal': round(item_kcal(it, kg)), 'kcal_manual': it.get('kcal') is not None, 'met': it.get('met')}
    for key in ('volume', 'notes', 'set_list', 'sets', 'reps', 'kg', 'km', 'steps', 'rpm'):
        if it.get(key) not in (None, '', []):
            out[key] = it[key]
    return out


def _meal_out(m):
    return {'id': m.id, 'meal_type': m.meal_type, 'description': m.description, 'portions': float(m.portions),
            'kcal': m.kcal, 'protein': m.protein}


def _day_dict(user, day, session, meals, kg, weight_entry):
    key = routine_key(session, day)
    items = day_items(user, session, day)
    training_kcal = round(sum(item_kcal(it, kg) for it in items))
    done = bool(session and session.done)
    meals_kcal = [m for m in meals if m.kcal is not None]
    eaten = sum(m.kcal for m in meals_kcal)
    base, base_method = base_burn(user, day, kg)
    spent = base + (training_kcal if done else 0)
    balance = {'eaten_kcal': eaten, 'base_burn_kcal': base, 'base_burn_method': base_method,
               'training_kcal': training_kcal if done else 0, 'spent_kcal': spent, 'difference_kcal': eaten - spent}
    if len(meals_kcal) < MIN_MEALS_FOR_BALANCE:
        balance['note'] = (f'Solo {len(meals_kcal)} comida(s) con calorías: la diferencia no es representativa '
                           f'(Vivir la considera con {MIN_MEALS_FOR_BALANCE} o más).')
    return {
        'date': day.isoformat(),
        'weekday': WEEKDAYS[day.weekday()],
        'routine': {'key': key, 'name': routine_info(user, key)['name'], 'chosen': bool(session and session.routine)},
        'training': {
            'done': done,
            'minutes': (session.minutes if session and session.minutes else round(sum(it.get('minutes') or 0 for it in items))),
            'kcal': training_kcal,
            'customized': bool(session and session.items is not None),
            'items': [_item_out(it, kg) for it in items],
        },
        'water_glasses': session.water if session else 0,
        'meals': [_meal_out(m) for m in meals],
        'meals_without_kcal': len(meals) - len(meals_kcal),
        'protein_meals': sum(1 for m in meals if m.protein),
        'body_weight': {'kg': kg, 'date': weight_entry.isoformat() if weight_entry else None,
                        'measured_this_day': weight_entry == day},
        'balance': balance,
    }


def get_day(user, date=None):
    day = parse_date(date)
    session = VivirSession.objects.filter(user=user, date=day).first()
    meals = list(VivirMeal.objects.filter(user=user, date=day).order_by('timestamp'))
    kg, weight_date = body_weight(user, day)
    return _day_dict(user, day, session, meals, kg, weight_date)


def get_range(user, start, end):
    start, end = parse_date(start), parse_date(end)
    if end < start:
        start, end = end, start
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise VivirError(f'El rango puede tener hasta {MAX_RANGE_DAYS} días.')
    sessions = {s.date: s for s in VivirSession.objects.filter(user=user, date__range=[start, end])}
    meals = {}
    for m in VivirMeal.objects.filter(user=user, date__range=[start, end]).order_by('timestamp'):
        meals.setdefault(m.date, []).append(m)
    weights = list(VivirBodyWeight.objects.filter(user=user).order_by('date'))

    def weight_on(day):
        entry = next((w for w in reversed(weights) if w.date <= day), weights[0] if weights else None)
        return (float(entry.weight_kg), entry.date) if entry else (DEFAULT_BODY_WEIGHT, None)

    days = []
    for i in range((end - start).days + 1):
        day = start + timedelta(days=i)
        kg, wdate = weight_on(day)
        full = _day_dict(user, day, sessions.get(day), meals.get(day, []), kg, wdate)
        t = full['training']
        days.append({
            'date': full['date'], 'weekday': full['weekday'], 'routine': full['routine']['name'],
            'trained': t['done'], 'training_minutes': t['minutes'] if t['done'] else 0,
            'training_kcal': t['kcal'] if t['done'] else 0,
            'logged_items': [i['name'] for i in t['items']] if t['customized'] else [],
            'water_glasses': full['water_glasses'],
            'meals': len(full['meals']), 'meals_with_kcal': len(full['meals']) - full['meals_without_kcal'],
            'eaten_kcal': full['balance']['eaten_kcal'], 'base_burn_kcal': full['balance']['base_burn_kcal'],
            'difference_kcal': full['balance']['difference_kcal'],
            'body_weight_kg': kg if wdate == day else None,
        })

    complete = [d for d in days if d['meals_with_kcal'] >= MIN_MEALS_FOR_BALANCE]
    in_range = [w for w in weights if start <= w.date <= end]
    summary = {
        'days': len(days),
        'days_trained': sum(d['trained'] for d in days),
        'training_minutes': sum(d['training_minutes'] for d in days),
        'training_kcal': sum(d['training_kcal'] for d in days),
        'eaten_kcal': sum(d['eaten_kcal'] for d in days),
        'water_glasses': sum(d['water_glasses'] for d in days),
        'days_with_complete_meals': len(complete),
        'avg_daily_difference_kcal': round(sum(d['difference_kcal'] for d in complete) / len(complete)) if complete else None,
    }
    if in_range:
        summary['weight'] = {'first': {'date': in_range[0].date.isoformat(), 'kg': float(in_range[0].weight_kg)},
                             'last': {'date': in_range[-1].date.isoformat(), 'kg': float(in_range[-1].weight_kg)},
                             'change_kg': round(float(in_range[-1].weight_kg - in_range[0].weight_kg), 1)}
    return {'start': start.isoformat(), 'end': end.isoformat(), 'summary': summary, 'days': days}
