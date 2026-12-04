// Vivir: Inicio (resumen semanal), Entrenamiento (sesión del día editable), Comidas y
// Pesos (peso corporal). La config (catálogo de ejercicios y comidas, rutinas, plan
// semanal) viene del servidor en window.VIVIR (ver VIVIR_* en views.py). Como en
// flexiones, el cliente manda su fecha local (YYYY-MM-DD).
(function () {
    const cfg = window.VIVIR;
    const { urls } = cfg;
    const DEFAULT_BODY_WEIGHT = 70;
    const WATER_GOAL = 8;
    // Gasto base aproximado (sin entrenar) para el balance: kcal por kg por día.
    const BASE_KCAL_PER_KG = 26;
    // Metabolismo basal × 1,2 = gasto de un día sin entrenar (vida diaria sedentaria).
    const ACTIVITY_FACTOR = 1.2;
    const DEFAULT_MIN_PER_REP = 0.25;
    const MIN_MEALS_FOR_BALANCE = 3;
    const EFFORTS = [
        { label: 'Suave', met: 2.5 },
        { label: 'Moderado', met: 3.5 },
        { label: 'Intenso', met: 5 },
        { label: 'Muy intenso', met: 8 },
    ];
    const MODES = [
        { key: 'reps', label: 'Series y repeticiones' },
        { key: 'cardio', label: 'Cardio (minutos, km, rpm o pasos)' },
        { key: 'free', label: 'Solo minutos' },
    ];

    let cycle = null;     // /vivir/api/data: perfil, peso corporal, ejercicios y comidas propias, últimas cargas
    let day = null;       // /vivir/api/day: sesión y comidas del día elegido
    let week = null;      // /vivir/api/week: días del período que muestra Inicio (semana o mes)
    let selected = null;  // día elegido en Entrenamiento / Comidas (YYYY-MM-DD)
    let view = 'week';    // vista de Inicio: day | week | month
    let anchor = null;    // fecha que define el período de Inicio
    let dayReq = 0;
    let weekReq = 0;

    // ---------- utilidades ----------
    const $ = (sel) => document.querySelector(sel);
    const pad = (n) => String(n).padStart(2, '0');
    const isoDate = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    const todayIso = () => isoDate(new Date());
    const parseIso = (s) => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); };
    const addDays = (s, n) => { const d = parseIso(s); d.setDate(d.getDate() + n); return isoDate(d); };
    const mondayOf = (s) => addDays(s, -((parseIso(s).getDay() + 6) % 7));
    const fmtShort = (s) => { const d = parseIso(s); return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}`; };
    const fmtLong = (s) => parseIso(s).toLocaleDateString('es-AR', { weekday: 'long', day: 'numeric', month: 'long' });
    const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
    const weekdayIndex = (s) => (parseIso(s).getDay() + 6) % 7; // lunes = 0
    const WEEKDAYS = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo'];
    const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const fmtNum = (n, dec = 1) => Number(n).toLocaleString('es-AR', { maximumFractionDigits: dec });
    const fmtKg = (n) => fmtNum(n, 1);
    const fmtSigned = (n) => `${n > 0 ? '+' : n < 0 ? '−' : '±'}${fmtNum(Math.abs(Math.round(n)), 0)}`;
    const fmtDiff = (n) => `${n > 0 ? '+' : n < 0 ? '−' : '±'}${fmtKg(Math.abs(n))}`;
    const numOrNull = (v) => (v === '' || v === null || v === undefined || Number.isNaN(Number(v)) ? null : Number(v));

    function toast(msg, isError) {
        const t = $('#toast');
        t.textContent = msg;
        t.classList.toggle('error', !!isError);
        t.classList.add('show');
        clearTimeout(toast._t);
        toast._t = setTimeout(() => t.classList.remove('show'), 2200);
    }

    async function api(url, body) {
        const opts = body === undefined ? {} : {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        };
        const res = await fetch(url, opts);
        if (res.status === 401) { window.location.reload(); throw new Error('No autorizado'); }
        const data = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(data.error || 'Error');
        return data;
    }

    // ---------- catálogo, rutinas y calorías ----------
    const catalog = () => (cycle ? cycle.custom_exercises : []).concat(cfg.exercises);
    const findEx = (name) => catalog().find((e) => e.name === name);
    // Rutinas fijas + las propias del usuario (clave 'u<id>'). Una propia borrada queda como
    // "Rutina borrada": los días que la usaban conservan sus ítems guardados.
    const allRoutines = () => cfg.routines.concat((cycle && cycle.custom_routines) || []);
    const routineBy = (key) => allRoutines().find((r) => r.key === key) || { key, name: 'Rutina borrada', kind: 'movilidad', items: [] };
    const ROUTINE_KINDS = [['fuerza', 'Fuerza'], ['gym', 'Gym'], ['cardio', 'Cardio'], ['movilidad', 'Movilidad']];
    const suggestedKey = (date) => cfg.weekPlan[weekdayIndex(date)];
    const routineKeyFor = (session, date) => (session && session.routine) || suggestedKey(date);

    // "3 × 8-12" -> { sets: 3, reps: 8 }
    function parseVolume(vol) {
        const m = /(\d+)\s*[×x]\s*(\d+)/.exec(vol || '');
        return m ? { sets: Number(m[1]), reps: Number(m[2]) } : null;
    }

    // Arma un ítem del día a partir de un ejercicio del catálogo.
    function makeItem(ex, volume, minutes, notes) {
        const mode = ex.mode || 'free';
        const item = { name: ex.name, volume: volume || '', notes: notes || '', met: ex.met, minutes, mode };
        if (mode === 'reps') {
            const pv = parseVolume(volume) || { sets: 3, reps: 10 };
            item.per_rep = Math.round((minutes / (pv.sets * pv.reps)) * 1000) / 1000 || DEFAULT_MIN_PER_REP;
        }
        return item;
    }

    function resolveRoutine(key) {
        return routineBy(key).items.map((it) => {
            const ex = findEx(it.ex) || { name: it.ex, met: 3, minutes: 10, volume: '' };
            return makeItem(ex, it.volume || ex.volume, ex.minutes, it.notes);
        });
    }

    const itemsFor = (session, date) => (session && session.items) || resolveRoutine(routineKeyFor(session, date));

    // Peso vigente en una fecha: el último registrado hasta ese día (o el primero si
    // la fecha es anterior a todos). body_weights viene del más nuevo al más viejo.
    function weightEntryFor(date) {
        const list = (cycle && cycle.body_weights) || [];
        return list.find((w) => w.date <= date) || list[list.length - 1] || null;
    }
    const bodyWeight = (date = selected) => { const w = weightEntryFor(date); return w ? w.weight_kg : DEFAULT_BODY_WEIGHT; };
    // kcal del ejercicio = (MET − 1) × 3,5 × kg / 200 × minutos. Se resta el MET de reposo
    // porque ese gasto ya está en el gasto base del día (si no, se contaría dos veces).
    const kcalOf = (met, minutes, date = selected) => (Math.max(met - 1, 0) * 3.5 * bodyWeight(date) / 200) * minutes;
    const hasManualKcal = (it) => it.kcal !== null && it.kcal !== undefined;
    // kcal de un ítem: las cargadas a mano o la estimación.
    const itemKcal = (it, date = selected) => (hasManualKcal(it) ? it.kcal : kcalOf(it.met || 0, it.minutes || 0, date));
    const totals = (items, date = selected) => items.reduce((acc, it) => ({
        minutes: acc.minutes + (it.minutes || 0),
        kcal: acc.kcal + itemKcal(it, date),
    }), { minutes: 0, kcal: 0 });

    // Gasto base diario ("por vivir", sin entrenar): Mifflin-St Jeor × 1,2 si hay perfil;
    // si no, una estimación por kg.
    function baseBurn(date = selected) {
        const kg = bodyWeight(date);
        const p = (cycle && cycle.profile) || {};
        if (p.sex && p.birth_year && p.height_cm) {
            const age = parseIso(date).getFullYear() - p.birth_year;
            const bmr = 10 * kg + 6.25 * p.height_cm - 5 * age + (p.sex === 'M' ? 5 : -161);
            return { kcal: bmr * ACTIVITY_FACTOR, exact: true };
        }
        return { kcal: kg * BASE_KCAL_PER_KG, exact: false };
    }

    // Esfuerzo (MET) según la velocidad, para bici y caminata/carrera con km anotados.
    // La bici es la fija del gym: sus km son de la máquina, más "rápidos" que en la calle.
    function metForSpeed(name, kmh) {
        if (/bici/i.test(name)) return kmh < 15 ? 3.5 : kmh < 20 ? 5 : kmh < 25 ? 6.8 : kmh < 30 ? 8.8 : 11;
        if (/camin|corr|trot/i.test(name)) return kmh < 4 ? 2.8 : kmh < 5.5 ? 3.5 : kmh < 6.5 ? 5 : kmh < 8 ? 7 : kmh < 10 ? 9.8 : 11.5;
        return null;
    }

    function effortOf(met) {
        const level = met < 3 ? 0 : met < 4.5 ? 1 : met < 6.5 ? 2 : 3;
        return { label: EFFORTS[level].label, dots: '●'.repeat(level + 1) + '○'.repeat(3 - level) };
    }

    function effortChip(it) {
        const e = effortOf(it.met || 0);
        const kcal = hasManualKcal(it) ? `${Math.round(it.kcal)} kcal` : `≈${Math.round(itemKcal(it))} kcal`;
        return `<span class="effort" title="${esc(it.met)} MET · ${esc(it.minutes)} min"><i>${e.dots}</i> ${e.label} · ${kcal}</span>`;
    }

    // Series registradas de un ítem: set_list, o el formato viejo (sets × reps con un solo kg).
    function setsOf(it) {
        if (it.set_list && it.set_list.length) return it.set_list.map((x) => ({ reps: x.reps ?? null, kg: x.kg ?? null }));
        if (it.sets && it.reps) return Array.from({ length: it.sets }, () => ({ reps: it.reps, kg: it.kg ?? null }));
        return [];
    }

    // Las caminatas registran pasos en lugar de rpm.
    const isWalk = (name) => /camin/i.test(name || '');

    // Lo registrado de un ítem ("3 × 10 · 20 kg", "35 min · 12,4 km · 80 rpm", "… · 8.000 pasos") o '' si no hay nada.
    function loggedText(it) {
        const sl = setsOf(it);
        if (it.mode === 'reps' && sl.length) {
            const same = sl.every((x) => x.reps === sl[0].reps && x.kg === sl[0].kg);
            if (same) return `${sl.length} × ${sl[0].reps ?? '?'}${sl[0].kg ? ` · ${fmtNum(sl[0].kg)} kg` : ''}`;
            const hasKg = sl.some((x) => x.kg);
            return `${sl.map((x) => `${x.reps ?? '?'}${hasKg ? `×${x.kg ? fmtNum(x.kg) : '–'}` : ''}`).join(' · ')}${hasKg ? ' kg' : ' reps'}`;
        }
        if (it.mode === 'cardio' && (it.km || it.rpm || it.steps || it.done)) {
            return [`${it.minutes} min`, it.km ? `${fmtNum(it.km, 2)} km` : '', it.rpm ? `${it.rpm} rpm` : '',
                it.steps ? `${fmtNum(it.steps, 0)} pasos` : ''].filter(Boolean).join(' · ');
        }
        // Solo minutos: cuenta como hecho cuando se anotó (done), aunque sean los de siempre.
        if (it.mode !== 'reps' && it.mode !== 'cardio' && it.done) return `${it.minutes} min`;
        return '';
    }

    // Última carga de un ejercicio anterior a la fecha (para precargar series, kg, km o minutos).
    function lastFor(name, date = selected) {
        const list = (cycle && cycle.recent && cycle.recent[name]) || [];
        return list.find((x) => x.date < date) || null;
    }

    // Esfuerzo de un ejercicio de series según el peso: con la serie más pesada en
    // heavy.kg o más pasa a heavy.met (como met_for_load en views.py).
    function metForLoad(ex, setList) {
        const top = Math.max(0, ...(setList || []).map((x) => x.kg || 0));
        return ex.heavy && top >= ex.heavy.kg ? ex.heavy.met : ex.met;
    }

    // ---------- pestañas ----------
    const TABS = ['inicio', 'entrenamiento', 'comidas', 'pesos'];
    function showTab(name) {
        document.querySelectorAll('.tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
        document.querySelectorAll('.panel').forEach((p) => p.classList.toggle('active', p.id === `panel-${name}`));
        $('#day-nav').classList.toggle('hidden', name !== 'entrenamiento' && name !== 'comidas');
        try { localStorage.setItem('vivir_tab', name); } catch (e) { /* sin storage */ }
    }
    document.querySelectorAll('.tab').forEach((b) => b.addEventListener('click', () => showTab(b.dataset.tab)));

    // ---------- hoja inferior ----------
    function openSheet(title, html, onMount) {
        $('#sheet-title').textContent = title;
        // Cuerpo nuevo en cada apertura: así no se acumulan los listeners de hojas anteriores.
        const old = $('#sheet-body');
        const fresh = old.cloneNode(false);
        old.replaceWith(fresh);
        fresh.innerHTML = html;
        $('#sheet').classList.remove('hidden');
        document.body.classList.add('sheet-open');
        if (onMount) onMount($('#sheet-body'));
    }
    function closeSheet() {
        $('#sheet').classList.add('hidden');
        document.body.classList.remove('sheet-open');
        $('#sheet-body').innerHTML = '';
    }
    $('#sheet-close').addEventListener('click', closeSheet);
    $('#sheet').addEventListener('click', (e) => { if (e.target.id === 'sheet') closeSheet(); });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeSheet(); });

    // ---------- Inicio: resumen por día, semana o mes ----------
    const VIEWS = ['day', 'week', 'month'];
    const MONTH_NAMES = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre'];
    const firstOfMonth = (s) => `${s.slice(0, 8)}01`;
    const addMonths = (s, n) => { const d = parseIso(firstOfMonth(s)); d.setMonth(d.getMonth() + n); return isoDate(d); };

    // Clave del período que contiene una fecha, para saber si estamos en el actual.
    const periodKey = (date) => (view === 'day' ? date : view === 'week' ? mondayOf(date) : firstOfMonth(date));

    function renderWeekNav() {
        document.querySelectorAll('.seg-btn').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
        const today = todayIso();
        if (view === 'day') {
            const long = fmtLong(anchor);
            $('#week-title').textContent = anchor === today ? `Hoy, ${long}` : cap(long);
        } else if (view === 'week') {
            const start = mondayOf(anchor);
            const s = parseIso(start), e = parseIso(addDays(start, 6));
            const month = (d) => d.toLocaleDateString('es-AR', { month: 'short' }).replace('.', '');
            $('#week-title').textContent = s.getMonth() === e.getMonth()
                ? `${s.getDate()} al ${e.getDate()} de ${month(e)}`
                : `${s.getDate()} ${month(s)} al ${e.getDate()} ${month(e)}`;
        } else {
            const d = parseIso(anchor);
            $('#week-title').textContent = `${cap(MONTH_NAMES[d.getMonth()])} ${d.getFullYear()}`;
        }
        const back = $('#week-today');
        back.textContent = view === 'day' ? 'Volver a hoy' : view === 'week' ? 'Volver a esta semana' : 'Volver a este mes';
        back.classList.toggle('hidden', periodKey(anchor) === periodKey(today));
    }

    // Lo que sale de un día: kcal de entrenamiento, comidas, balance.
    function dayStats(d) {
        const t = totals(itemsFor(d, d.date), d.date);
        return { t, burned: d.done ? t.kcal : 0 };
    }
    const kcalText = (t) => `≈ ${Math.round(t.kcal)}`;

    // Desglose "comido − gasto base − entrenamiento" de un día (Comidas e Inicio diario).
    function dayBalanceHtml(date, eaten, knownCount, done, trainingKcal) {
        const base = baseBurn(date);
        const training = done ? Math.round(trainingKcal) : 0;
        const diff = eaten - Math.round(base.kcal + training);
        return `
            <div class="day-balance">
                <div class="db-row"><span>Comido</span><b>${knownCount ? eaten : 0} kcal</b></div>
                <div class="db-row"><span>Gasto base (por vivir)${base.exact ? '' : ' · estimado'} <button type="button" class="link-btn" data-profile>Ajustar</button></span><b>− ${fmtNum(Math.round(base.kcal), 0)} kcal</b></div>
                <div class="db-row"><span>Entrenamiento${done ? '' : ' (sin completar)'}</span><b>− ${training} kcal</b></div>
                <div class="db-row db-total ${knownCount ? (diff < 0 ? 'neg' : 'pos') : ''}"><span>Diferencia del día</span><b>${knownCount ? `${fmtSigned(diff)} kcal` : '—'}</b></div>
                ${knownCount && knownCount < MIN_MEALS_FOR_BALANCE ? '<small class="muted">Faltan comidas con kcal: la diferencia todavía no es real.</small>' : ''}
            </div>`;
    }

    function summaryHtml(days) {
        let done = 0, minutes = 0, burned = 0, eaten = 0, water = 0, mealsN = 0, protein = 0;
        const balances = [];
        days.forEach((d) => {
            const st = dayStats(d);
            if (d.done) { done += 1; burned += st.burned; }
            minutes += d.minutes || 0;
            eaten += d.meals.kcal;
            water += d.water;
            mealsN += d.meals.count;
            protein += d.meals.protein;
            // Solo días con al menos 3 comidas con kcal: con menos, el balance engaña.
            if (d.meals.kcal_known >= MIN_MEALS_FOR_BALANCE) balances.push(d.meals.kcal - (baseBurn(d.date).kcal + st.burned));
        });
        const n = days.length;
        const single = n === 1;
        const avgBalance = balances.length ? balances.reduce((a, b) => a + b, 0) / balances.length : null;
        const grid = `
            ${single ? '' : `<div class="progress"><div style="width:${(done / n) * 100}%"></div></div>`}
            <div class="stats-grid">
                <div><b class="${done === n ? 'ok' : ''}">${single ? (done ? '✓' : '—') : `${done}/${n}`}</b><span>${single ? 'entrenamiento' : 'entrenamientos'}</span></div>
                <div><b>${minutes}</b><span>minutos</span></div>
                <div><b>≈ ${Math.round(burned)}</b><span>kcal entrenando</span></div>
                <div><b>${eaten || '—'}</b><span>kcal comidas</span></div>
                <div><b>${mealsN ? `${protein}/${mealsN}` : '—'}</b><span>comidas con proteína</span></div>
                ${waterTileHtml(days, water)}
            </div>`;
        if (single) {
            const d = days[0];
            return grid + dayBalanceHtml(d.date, d.meals.kcal, d.meals.kcal_known, d.done, dayStats(d).t.kcal);
        }
        return `${grid}
            <div class="balance ${avgBalance === null ? '' : avgBalance < 0 ? 'neg' : 'pos'}">
                <span>Balance estimado</span>
                <b>${avgBalance === null ? '—' : `${fmtSigned(avgBalance)} kcal/día`}</b>
                <small>${avgBalance === null
                    ? `Aparece en los días con al menos ${MIN_MEALS_FOR_BALANCE} comidas con kcal anotadas.`
                    : `Comido − (gasto base + entrenamiento), promedio de ${balances.length} ${balances.length === 1 ? 'día' : 'días'} con las comidas anotadas.`}
                    Gasto base ≈ ${fmtNum(Math.round(baseBurn(days[0].date).kcal), 0)} kcal/día${baseBurn(days[0].date).exact ? '' : ' (estimado)'}. <button type="button" class="link-btn" data-profile>Ajustar</button></small>
            </div>`;
    }

    // Día al que suma/resta el cuadro de agua: el día visto, o hoy si está en el período.
    function waterTarget(days) {
        if (view === 'day') return days[0].date;
        const today = todayIso();
        return days.some((d) => d.date === today) ? today : null;
    }

    function waterTileHtml(days, water) {
        const date = waterTarget(days);
        if (!date) return `<div><b>${water}</b><span>vasos de agua</span></div>`;
        const hint = view === 'day' ? '' : ' (hoy)';
        return `<button type="button" class="stat-tap" data-water-tap="${date}" title="Tocá para sumar un vaso${hint}, dos veces para restar" aria-label="Vasos de agua: ${water}. Tocá para sumar uno${hint}, dos veces para restar">
                    <b>${water}</b><span>vasos de agua 💧</span></button>`;
    }

    function weekRowsHtml(days, today) {
        return days.map((d) => {
            const r = routineBy(routineKeyFor(d, d.date));
            const { t } = dayStats(d);
            const wd = WEEKDAYS[weekdayIndex(d.date)];
            return `
            <div class="wd-row kind-${r.kind} ${d.date === today ? 'is-today' : ''} ${d.date > today ? 'is-future' : ''}">
                <button type="button" class="wd-main" data-open="${d.date}" title="Ver el día">
                    <span class="wd-day">${cap(wd)} <small>${fmtShort(d.date)}</small></span>
                    <span class="wd-routine">${esc(r.name)}${d.done ? ` · ${d.minutes || Math.round(t.minutes)} min · ${kcalText(t)} kcal` : ''}</span>
                    <span class="wd-icons">
                        <span title="Kcal comidas" class="${d.meals.count ? '' : 'off'}">🍽 ${d.meals.kcal_known ? d.meals.kcal : '—'}</span>
                        <span title="Vasos de agua" class="${d.water ? '' : 'off'}">💧 ${d.water}</span>
                    </span>
                </button>
                <label class="check wd-check"><input type="checkbox" data-date="${d.date}" class="track-done" ${d.done ? 'checked' : ''} aria-label="Completada ${esc(wd)} ${fmtShort(d.date)}"></label>
            </div>`;
        }).join('');
    }

    function monthGridHtml(days, today) {
        const lead = weekdayIndex(days[0].date);
        const cells = Array.from({ length: lead }, () => '<span class="mc-cell mc-empty"></span>').concat(days.map((d) => {
            const r = routineBy(routineKeyFor(d, d.date));
            const label = `${cap(fmtLong(d.date))}: ${r.name}${d.done ? ', completada' : ''}`;
            return `
                <button type="button" class="mc-cell kind-${r.kind} ${d.done ? 'is-done' : ''} ${d.date === today ? 'is-today' : ''} ${d.date > today ? 'is-future' : ''}" data-open-day="${d.date}" title="${esc(label)}" aria-label="${esc(label)}">
                    <span class="mc-num">${parseIso(d.date).getDate()}</span>
                    <span class="mc-dots"><i class="${d.meals.count ? 'on' : ''}" title="Comidas"></i><i class="water ${d.water >= WATER_GOAL ? 'on' : d.water ? 'half' : ''}" title="Agua"></i></span>
                </button>`;
        }));
        return `
            <div class="mc-head">${['L', 'M', 'M', 'J', 'V', 'S', 'D'].map((x) => `<span>${x}</span>`).join('')}</div>
            <div class="mc-grid">${cells.join('')}</div>
            <div class="mc-legend"><span><i class="sw done"></i> entrenado</span><span><i class="sw meal"></i> comidas</span><span><i class="sw water"></i> agua (8+)</span></div>`;
    }

    function dayDetailHtml(d) {
        const r = routineBy(routineKeyFor(d, d.date));
        const items = itemsFor(d, d.date);
        const logged = items.map((it) => [it, loggedText(it)]).filter(([, txt]) => txt);
        return `
            <div class="dd-head kind-${r.kind}">
                <div><b>${esc(r.name)}</b><span class="muted">${d.done ? `Completada · ${d.minutes || Math.round(dayStats(d).t.minutes)} min · ${kcalText(dayStats(d).t)} kcal` : 'Sin completar'}</span></div>
                <label class="check"><input type="checkbox" data-date="${d.date}" class="track-done" ${d.done ? 'checked' : ''} aria-label="Sesión completada"></label>
            </div>
            ${logged.length ? `<ul class="dd-logged">${logged.map(([it, txt]) => `<li><span>${esc(it.name)}</span><b>${esc(txt)}</b></li>`).join('')}</ul>` : ''}`;
    }

    function renderWeek() {
        if (!week || !cycle) return;
        if ((view === 'month') !== (week.span === 'month')) return; // falta la respuesta del período nuevo
        const today = todayIso();
        let days = week.days;
        if (view === 'day') days = days.filter((d) => d.date === anchor);
        if (!days.length) return; // todavía llegando la respuesta del período nuevo
        $('#week-summary').innerHTML = summaryHtml(days);
        $('#week-days').className = `card week-days view-${view}`;
        $('#week-days').innerHTML = view === 'week' ? weekRowsHtml(days, today)
            : view === 'month' ? monthGridHtml(days, today)
                : dayDetailHtml(days[0]);
    }

    async function selectAnchor(date) {
        anchor = date;
        renderWeekNav();
        await loadWeek();
    }

    function setView(v) {
        view = v;
        try { localStorage.setItem('vivir_view', v); } catch (e) { /* sin storage */ }
        selectAnchor(anchor);
    }

    // Cuadro de agua del resumen: un toque suma un vaso, dos toques seguidos restan uno.
    // El primer toque espera un instante por si llega el segundo.
    const WATER_DOUBLE_TAP_MS = 320;
    let waterTap = null;
    function changeWater(date, delta) {
        const d = week && week.days.find((x) => x.date === date);
        const current = d ? d.water : 0;
        const next = Math.max(0, current + delta);
        if (next === current) return;
        if (d) { d.water = next; renderWeek(); }
        saveSession(date, { water: next }, `Agua: ${next} ${next === 1 ? 'vaso' : 'vasos'}`);
    }
    $('#week-summary').addEventListener('click', (e) => {
        const tile = e.target.closest('[data-water-tap]');
        if (!tile) return;
        const date = tile.dataset.waterTap;
        if (waterTap && waterTap.date === date) {
            clearTimeout(waterTap.timer);
            waterTap = null;
            changeWater(date, -1);
            return;
        }
        if (waterTap) { clearTimeout(waterTap.timer); changeWater(waterTap.date, 1); }
        waterTap = { date, timer: setTimeout(() => { waterTap = null; changeWater(date, 1); }, WATER_DOUBLE_TAP_MS) };
    });

    const step = (dir) => (view === 'day' ? addDays(anchor, dir) : view === 'week' ? addDays(mondayOf(anchor), 7 * dir) : addMonths(anchor, dir));
    $('#week-prev').addEventListener('click', () => selectAnchor(step(-1)));
    $('#week-next').addEventListener('click', () => selectAnchor(step(1)));
    $('#week-today').addEventListener('click', () => selectAnchor(todayIso()));
    document.querySelectorAll('.seg-btn').forEach((b) => b.addEventListener('click', () => setView(b.dataset.view)));

    function openDay(date, tab) {
        showTab(tab);
        selectDate(date);
        window.scrollTo({ top: 0, behavior: 'smooth' });
    }

    $('#week-days').addEventListener('click', (e) => {
        const dayCell = e.target.closest('[data-open-day]');
        if (dayCell) { view = 'day'; anchor = dayCell.dataset.openDay; setView('day'); return; }
        const btn = e.target.closest('[data-open]');
        if (btn) openDay(btn.dataset.open, 'entrenamiento');
    });
    $('#week-days').addEventListener('change', (e) => {
        if (!e.target.classList.contains('track-done')) return;
        const date = e.target.dataset.date;
        const fields = { done: e.target.checked };
        const d = week.days.find((x) => x.date === date);
        if (e.target.checked && d && !d.minutes) fields.minutes = Math.round(dayStats(d).t.minutes);
        saveSession(date, fields, e.target.checked ? '¡Sesión completada!' : 'Guardado');
    });

    // Botón "+": agregar entrenamiento, comida o agua al día que se está viendo (o a hoy).
    function openAddMenu() {
        const date = view === 'day' ? anchor : todayIso();
        const d = week && week.days.find((x) => x.date === date);
        const r = routineBy(routineKeyFor(d, date));
        let water = d ? d.water : 0;
        const when = date === todayIso() ? 'hoy' : fmtLong(date);
        openSheet(`Agregar · ${when}`, `
            <button type="button" class="add-option" data-add="training">
                <span class="add-icon">🏋️</span>
                <span><b>Entrenamiento</b><small>${esc(r.name)} · anotar series, minutos o km</small></span>
            </button>
            <button type="button" class="add-option" data-add="meal">
                <span class="add-icon">🍽</span>
                <span><b>Comida</b><small>Elegí de tu lista o agregá una nueva</small></span>
            </button>
            <div class="add-option add-water">
                <span class="add-icon">💧</span>
                <span><b>Agua</b><small id="aw-text"></small></span>
                <span class="water-ctrl">
                    <button type="button" class="round-btn" data-water="-1" aria-label="Un vaso menos">−</button>
                    <b id="aw-count"></b>
                    <button type="button" class="round-btn" data-water="1" aria-label="Un vaso más">+</button>
                </span>
            </div>`, (body) => {
            const paint = () => {
                body.querySelector('#aw-count').textContent = water;
                body.querySelector('#aw-text').textContent = `${water} de ${WATER_GOAL} vasos`;
            };
            paint();
            body.addEventListener('click', async (e) => {
                const opt = e.target.closest('[data-add]');
                if (opt) {
                    closeSheet();
                    if (opt.dataset.add === 'training') return openDay(date, 'entrenamiento');
                    openDay(date, 'comidas');
                    setTimeout(() => $('#m-desc').focus(), 300);
                    return;
                }
                const w = e.target.closest('[data-water]');
                if (!w) return;
                const next = Math.max(0, water + Number(w.dataset.water));
                if (next === water) return;
                water = next;
                paint();
                await saveSession(date, { water }, `Agua: ${water} ${water === 1 ? 'vaso' : 'vasos'}`);
            });
        });
    }
    $('#add-fab').addEventListener('click', openAddMenu);

    // ---------- navegación de días ----------
    function renderDayNav() {
        const long = fmtLong(selected);
        $('#day-title').textContent = selected === todayIso() ? `Hoy, ${long}` : cap(long);
        $('#day-picker').value = selected;
        $('#day-today').classList.toggle('hidden', selected === todayIso());
    }

    async function selectDate(date) {
        selected = date;
        renderDayNav();
        await loadDay();
    }

    $('#day-prev').addEventListener('click', () => selectDate(addDays(selected, -1)));
    $('#day-next').addEventListener('click', () => selectDate(addDays(selected, 1)));
    $('#day-today').addEventListener('click', () => selectDate(todayIso()));
    $('#day-picker').addEventListener('change', (e) => { if (e.target.value) selectDate(e.target.value); });

    // ---------- Entrenamiento: sesión del día ----------
    function renderSession() {
        const s = day.session;
        const key = routineKeyFor(s, selected);
        const routine = routineBy(key);
        const sugKey = suggestedKey(selected);
        const items = itemsFor(s, selected);
        const t = totals(items);
        const dayNote = key === sugKey ? cfg.dayNotes[weekdayIndex(selected)] : '';
        const card = $('#session-card');
        card.className = `card day-card kind-${routine.kind}`;
        card.innerHTML = `
            <div class="day-head">
                <h3>${esc(routine.name)}</h3>
                <button type="button" class="btn-ghost" id="change-routine">Cambiar</button>
            </div>
            ${key !== sugKey ? `<span class="suggested">Sugerida para el ${WEEKDAYS[weekdayIndex(selected)]}: ${esc(routineBy(sugKey).name)}</span>` : ''}
            ${dayNote ? `<span class="ex-notes">${esc(dayNote)}</span>` : ''}
            ${routine.note ? `<span class="ex-notes">${esc(routine.note)}</span>` : ''}
            <ul class="ex-list">
                ${items.map((it, i) => {
                    const logged = loggedText(it);
                    const prev = logged ? null : lastFor(it.name);
                    const prevText = prev ? loggedText({ mode: it.mode, ...prev }) : '';
                    return `
                <li class="${logged ? 'is-logged' : ''}">
                    <button type="button" class="ex-row ex-open" data-index="${i}" title="Anotar series, reps, kg o km">
                        <span class="ex-name">${esc(it.name)}</span>
                        <span class="ex-vol">${logged ? `✓ ${esc(logged)}` : esc(it.volume)}</span>
                    </button>
                    ${logged && it.volume ? `<span class="ex-notes">Objetivo: ${esc(it.volume)}</span>` : ''}
                    ${prevText ? `<span class="ex-notes ex-last">Última vez (${fmtShort(prev.date)}): ${esc(prevText)}</span>` : ''}
                    ${it.notes ? `<span class="ex-notes">${esc(it.notes)}</span>` : ''}
                    <div class="ex-actions">
                        ${effortChip(it)}
                        <button type="button" class="ex-log ex-open" data-index="${i}">✎ ${logged ? 'Editar' : 'Anotar'}</button>
                        <button type="button" class="ex-remove" data-index="${i}" aria-label="Quitar ${esc(it.name)}" title="Quitar">✕</button>
                    </div>
                </li>`;
                }).join('') || '<li class="empty">Sin ítems. Agregá alguno.</li>'}
            </ul>
            <button type="button" class="add-item" id="add-item">+ Agregar ítem</button>
            ${s.items ? `<div class="custom-row"><span>Hay cambios o registros guardados en este día</span><button type="button" class="link-btn" id="reset-items">Restablecer</button></div>` : ''}
            <div class="session-totals">
                <span>≈ <b>${Math.round(t.minutes)}</b> min · ≈ <b>${Math.round(t.kcal)}</b> kcal</span>
                <button type="button" class="link-btn" id="edit-weight">${weightEntryFor(selected) ? `con ${fmtKg(bodyWeight())} kg ✎` : `Registrá tu peso (uso ${DEFAULT_BODY_WEIGHT} kg)`}</button>
            </div>
            <div class="done-box">
                <label class="check"><input type="checkbox" id="day-done" ${s.done ? 'checked' : ''}> Sesión completada</label>
                <span class="min-wrap muted"><input type="number" id="day-min" class="input input-min" min="0" max="1440" inputmode="numeric" value="${s.minutes || ''}" placeholder="${Math.round(t.minutes)}"> min</span>
            </div>`;
    }

    $('#session-card').addEventListener('click', (e) => {
        const target = e.target.closest('button');
        if (!target) return;
        if (target.id === 'change-routine') return openRoutinePicker();
        if (target.id === 'add-item') return openAddItem();
        if (target.id === 'reset-items') {
            if (!confirm('Se vuelve a la rutina original y se pierden los registros de este día (series, kg, km). ¿Seguir?')) return;
            return saveSession(selected, { items: null }, 'Rutina restablecida');
        }
        if (target.id === 'edit-weight') return openBodyWeight();
        if (target.classList.contains('ex-remove')) {
            const items = itemsFor(day.session, selected).slice();
            const [removed] = items.splice(Number(target.dataset.index), 1);
            return saveSession(selected, { items }, `Quitado: ${removed.name}`);
        }
        if (target.classList.contains('ex-open')) return openItemEditor(Number(target.dataset.index));
    });

    $('#session-card').addEventListener('change', (e) => {
        if (e.target.id === 'day-done') {
            const fields = { done: e.target.checked };
            // Si no anotó minutos, al completar usa la duración estimada.
            if (e.target.checked && !day.session.minutes) fields.minutes = Math.round(totals(itemsFor(day.session, selected)).minutes);
            saveSession(selected, fields, e.target.checked ? '¡Sesión completada!' : 'Guardado');
        }
        if (e.target.id === 'day-min') saveSession(selected, { minutes: e.target.value || 0 });
    });

    // Anotar lo hecho en un ítem: series/reps/kg (fuerza), minutos/km/rpm o pasos (cardio) o minutos.
    function openItemEditor(index) {
        const items = itemsFor(day.session, selected);
        const it = items[index];
        const ex = findEx(it.name);
        const mode = it.mode || (ex && ex.mode) || 'free';
        const last = lastFor(it.name);
        const target = parseVolume(it.volume);
        const lastText = last
            ? `Última vez (${fmtShort(last.date)}): ${loggedText({ mode, ...last }) || `${last.minutes} min`}` : '';
        const val = (v) => (v === null || v === undefined ? '' : v);
        // Sin nada anotado hoy, los campos arrancan con la última carga.
        const pre = !loggedText({ ...it, mode }) && last ? { ...it, ...last } : it;

        let fields;
        // Series iniciales: las del día, o las de la última vez, o las del objetivo.
        let initialSets = setsOf(it);
        if (!initialSets.length && last) initialSets = setsOf({ mode, ...last });
        if (!initialSets.length) {
            initialSets = Array.from({ length: target ? target.sets : 3 }, () => ({ reps: target ? target.reps : null, kg: null }));
        }
        const setRow = (st, n) => `
            <div class="set-row">
                <span class="set-n">${n}</span>
                <input type="number" class="input set-reps" min="0" max="500" inputmode="numeric" value="${val(st.reps)}" placeholder="reps" aria-label="Reps de la serie ${n}">
                <span class="set-x">×</span>
                <input type="number" class="input set-kg" min="0" max="1000" step="0.5" inputmode="decimal" value="${val(st.kg)}" placeholder="kg" aria-label="Kg de la serie ${n}">
                <span class="set-unit">kg</span>
                <button type="button" class="set-del" aria-label="Quitar serie ${n}" title="Quitar serie">✕</button>
            </div>`;

        if (mode === 'reps') {
            fields = `
                <div class="set-head"><span>Serie</span><span>Reps</span><span></span><span>Peso</span></div>
                <div class="set-rows" id="ie-sets">${initialSets.map((st, i) => setRow(st, i + 1)).join('')}</div>
                <button type="button" class="btn-ghost add-set" id="ie-add-set">+ Agregar serie</button>`;
        } else if (mode === 'cardio') {
            fields = `
                <div class="grid-3">
                    <div class="field"><label for="ie-min">Minutos</label><input type="number" id="ie-min" class="input" min="0" max="600" inputmode="numeric" value="${val(pre.minutes)}"></div>
                    <div class="field"><label for="ie-km">Km</label><input type="number" id="ie-km" class="input" min="0" max="500" step="0.1" inputmode="decimal" value="${val(pre.km)}" placeholder="opcional"></div>
                    ${isWalk(it.name)
                        ? `<div class="field"><label for="ie-steps">Pasos</label><input type="number" id="ie-steps" class="input" min="0" max="200000" step="1" inputmode="numeric" value="${val(pre.steps)}" placeholder="opcional"></div>`
                        : `<div class="field"><label for="ie-rpm">RPM</label><input type="number" id="ie-rpm" class="input" min="0" max="300" inputmode="numeric" value="${val(pre.rpm)}" placeholder="opcional"></div>`}
                </div>`;
        } else {
            fields = `<div class="field"><label for="ie-min">Minutos</label><input type="number" id="ie-min" class="input" min="0" max="600" inputmode="numeric" value="${val(pre.minutes)}"></div>`;
        }

        openSheet(it.name, `
            <form class="picked" id="ie-form" autocomplete="off">
                ${it.volume ? `<span class="muted">Objetivo: <b>${esc(it.volume)}</b></span>` : ''}
                ${lastText ? `<span class="muted">${esc(lastText)}</span>` : ''}
                ${fields}
                <div class="kcal-field">
                    <label for="ie-kcal">Calorías</label>
                    <div class="kcal-row">
                        <input type="number" id="ie-kcal" class="input" min="0" max="5000" inputmode="numeric" value="${val(it.kcal)}">
                        <button type="button" class="link-btn" id="ie-kcal-auto">Automático</button>
                    </div>
                    <span class="kcal-hint" id="ie-kcal-hint"></span>
                </div>
                <div class="ie-preview" id="ie-preview"></div>
                <button type="submit" class="btn">Guardar</button>
                <div class="form-error" id="ie-error"></div>
            </form>`, (body) => {
            const q = (sel) => body.querySelector(sel);

            // Ítem resultante con los valores del formulario (y minutos/esfuerzo recalculados).
            function build() {
                const next = { ...it, mode };
                if (mode === 'reps') {
                    // Cada serie con sus reps y kg; las kcal salen del total de repeticiones.
                    const setList = [...body.querySelectorAll('.set-row')].map((row) => ({
                        reps: numOrNull(row.querySelector('.set-reps').value),
                        kg: numOrNull(row.querySelector('.set-kg').value),
                    })).filter((x) => x.reps !== null || x.kg !== null)
                        .map((x) => Object.fromEntries(Object.entries(x).filter(([, v]) => v !== null)));
                    delete next.sets; delete next.reps; delete next.kg; // formato viejo
                    next.set_list = setList.length ? setList : null;
                    const perRep = it.per_rep || (target ? it.minutes / (target.sets * target.reps) : DEFAULT_MIN_PER_REP);
                    next.per_rep = Math.round(perRep * 1000) / 1000;
                    const totalReps = setList.reduce((a, x) => a + (x.reps || 0), 0);
                    if (totalReps) next.minutes = Math.max(1, Math.round(totalReps * perRep));
                    if (ex) next.met = metForLoad(ex, setList);
                } else {
                    next.minutes = numOrNull(q('#ie-min').value) || 0;
                    next.done = true;
                    if (mode === 'cardio') {
                        next.km = numOrNull(q('#ie-km').value);
                        if (isWalk(it.name)) next.steps = numOrNull(q('#ie-steps').value);
                        else next.rpm = numOrNull(q('#ie-rpm').value);
                        const baseMet = ex ? ex.met : it.met;
                        const fromSpeed = next.km && next.minutes ? metForSpeed(it.name, next.km / (next.minutes / 60)) : null;
                        next.met = fromSpeed || baseMet;
                    }
                }
                // Vacío = automático; con un número, esas kcal pisan la estimación.
                next.kcal = numOrNull(q('#ie-kcal').value);
                Object.keys(next).forEach((k) => { if (next[k] === null) delete next[k]; });
                return next;
            }

            function preview() {
                const next = build();
                const auto = Math.round(kcalOf(next.met, next.minutes));
                const manual = hasManualKcal(next);
                const speed = next.mode === 'cardio' && next.km && next.minutes ? ` · ${fmtNum(next.km / (next.minutes / 60))} km/h` : '';
                q('#ie-kcal').placeholder = `≈ ${auto} (automático)`;
                q('#ie-kcal-auto').classList.toggle('hidden', !manual);
                q('#ie-kcal-hint').textContent = manual
                    ? `Cargadas a mano. La estimación da ≈ ${auto} kcal.`
                    : 'Se calculan solas; escribí otro número si la máquina marca distinto.';
                q('#ie-preview').innerHTML = `≈ <b>${Math.round(next.minutes)}</b> min · ${manual ? '' : '≈ '}<b>${Math.round(itemKcal(next))}</b> kcal · ${effortOf(next.met).label}${speed}`;
            }

            q('#ie-kcal-auto').addEventListener('click', () => { q('#ie-kcal').value = ''; preview(); });

            body.addEventListener('input', preview);
            if (mode === 'reps') {
                const renumber = () => body.querySelectorAll('.set-row').forEach((row, i) => { row.querySelector('.set-n').textContent = i + 1; });
                q('#ie-add-set').addEventListener('click', () => {
                    const rows = body.querySelectorAll('.set-row');
                    const prevRow = rows[rows.length - 1];
                    const copy = prevRow
                        ? { reps: numOrNull(prevRow.querySelector('.set-reps').value), kg: numOrNull(prevRow.querySelector('.set-kg').value) }
                        : { reps: target ? target.reps : null, kg: null };
                    q('#ie-sets').insertAdjacentHTML('beforeend', setRow(copy, rows.length + 1));
                    q('#ie-sets .set-row:last-child .set-reps').focus();
                    preview();
                });
                q('#ie-sets').addEventListener('click', (e) => {
                    const del = e.target.closest('.set-del');
                    if (!del) return;
                    del.closest('.set-row').remove();
                    renumber();
                    preview();
                });
            }
            preview();
            const first = q('input');
            if (first) first.focus();
            q('#ie-form').addEventListener('submit', async (e) => {
                e.preventDefault();
                const list = itemsFor(day.session, selected).slice();
                list[index] = build();
                closeSheet();
                await saveSession(selected, { items: list }, `Anotado: ${it.name}`);
            });
        });
    }

    // Elegir rutina: muestra todas, con sus ítems y la sugerencia de días.
    function openRoutinePicker() {
        const current = routineKeyFor(day.session, selected);
        const sugKey = suggestedKey(selected);
        const html = `<button type="button" class="btn-ghost new-routine" id="rt-new">+ Crear rutina nueva</button>` + allRoutines().map((r) => {
            const items = resolveRoutine(r.key);
            const t = totals(items);
            const days = cfg.weekPlan.map((k, i) => (k === r.key ? WEEKDAYS[i] : null)).filter(Boolean);
            return `
            <div role="button" tabindex="0" class="card day-card routine-option kind-${r.kind} ${r.key === current ? 'is-selected' : ''}" data-key="${r.key}">
                <div class="day-head">
                    <h3>${esc(r.name)}</h3>
                    ${r.key === current ? '<span class="chip">Elegida</span>' : r.key === sugKey ? '<span class="chip">Sugerida hoy</span>' : ''}
                    ${r.custom ? `<button type="button" class="ex-remove rt-del" data-del="${r.id}" aria-label="Borrar la rutina ${esc(r.name)}" title="Borrar rutina">✕</button>` : ''}
                </div>
                <span class="routine-meta">${r.custom ? 'Tuya' : days.length ? `Toca: ${days.join(', ')}` : 'Alternativa'} · ≈ ${Math.round(t.minutes)} min · ≈ ${Math.round(t.kcal)} kcal</span>
                <ul class="ex-list">${items.map((it) => `
                    <li><div class="ex-row"><span class="ex-name">${esc(it.name)}</span><span class="ex-vol">${esc(it.volume)}</span></div></li>`).join('')}
                </ul>
            </div>`;
        }).join('');
        openSheet('Elegir rutina', html, (body) => {
            body.addEventListener('keydown', (e) => {
                if (e.key === 'Enter' && e.target.classList.contains('routine-option')) e.target.click();
            });
            body.addEventListener('click', async (e) => {
                if (e.target.closest('#rt-new')) return openRoutineCreator();
                const del = e.target.closest('.rt-del');
                if (del) {
                    if (!confirm('¿Borrar esta rutina? Los días que ya la usaron conservan sus ejercicios.')) return;
                    try {
                        await api(urls.routineDelete + del.dataset.del, {});
                        await refresh();
                        await selectDate(selected); // el día puede haber usado esa rutina
                        openRoutinePicker();
                        toast('Rutina borrada');
                    } catch (err) { toast(err.message, true); }
                    return;
                }
                const opt = e.target.closest('.routine-option');
                if (!opt) return;
                const key = opt.dataset.key;
                if (day.session.items && key !== current && !confirm('Este día tiene cambios o registros. Al cambiar de rutina se pierden. ¿Seguir?')) return;
                closeSheet();
                await saveSession(selected, { routine: key === sugKey ? '' : key }, `Rutina: ${routineBy(key).name}`);
            });
        });
    }

    // Crear rutina propia: nombre, tipo y ejercicios. Arranca con los ejercicios de este día
    // marcados (así se puede armar el día con "+ Agregar ítem" y guardarlo como rutina).
    function openRoutineCreator() {
        const dayItems = itemsFor(day.session, selected).filter((it) => findEx(it.name));
        const inDay = new Map(dayItems.map((it) => [it.name, it]));
        const rest = catalog().filter((e) => !inDay.has(e.name));
        const row = (name, vol, checked) => `
            <label class="rt-ex"><input type="checkbox" value="${esc(name)}" data-vol="${esc(vol || '')}" ${checked ? 'checked' : ''}>
                <span>${esc(name)}</span><small class="muted">${esc(vol || '')}</small></label>`;
        openSheet('Nueva rutina', `
            <form class="picked" id="rt-form" autocomplete="off">
                <div class="field"><label for="rt-name">Nombre</label><input type="text" id="rt-name" class="input" maxlength="60" required placeholder="Ej: Brazos rápida"></div>
                <div class="field"><label for="rt-kind">Tipo</label>
                    <select id="rt-kind" class="input">${ROUTINE_KINDS.map(([k, l]) => `<option value="${k}">${l}</option>`).join('')}</select>
                </div>
                ${dayItems.length ? `<span class="section-label">Del día</span>${dayItems.map((it) => row(it.name, it.volume, true)).join('')}` : ''}
                <span class="section-label">Más ejercicios</span>
                ${rest.map((e) => row(e.name, e.volume, false)).join('')}
                <button type="submit" class="btn">Crear y usar hoy</button>
                <div class="form-error" id="rt-error"></div>
            </form>`, (body) => {
            const q = (sel) => body.querySelector(sel);
            q('#rt-name').focus();
            q('#rt-form').addEventListener('submit', async (e) => {
                e.preventDefault();
                const items = [...body.querySelectorAll('.rt-ex input:checked')].map((c) => ({ ex: c.value, volume: c.dataset.vol }));
                if (!items.length) { q('#rt-error').textContent = 'Elegí al menos un ejercicio.'; return; }
                try {
                    const res = await api(urls.routine, { name: q('#rt-name').value.trim(), kind: q('#rt-kind').value, items });
                    cycle.custom_routines = (cycle.custom_routines || []).concat(res.routine);
                    closeSheet();
                    await saveSession(selected, { routine: res.routine.key }, `Rutina creada: ${res.routine.name}`);
                } catch (err) { q('#rt-error').textContent = err.message; }
            });
        });
    }

    // Agregar ítem: sugiere del catálogo (fijo + propios) o crea uno nuevo.
    function openAddItem() {
        openSheet('Agregar ítem', `
            <input type="search" class="input" id="ai-search" placeholder="Buscar ejercicio…" autocomplete="off">
            <div class="suggest-list" id="ai-list"></div>
            <div id="ai-picked"></div>
            <button type="button" class="btn-ghost" id="ai-new">+ Crear ejercicio nuevo</button>
            <form class="picked hidden" id="ai-create" autocomplete="off">
                <span class="picked-name">Nuevo ejercicio</span>
                <div class="field"><label for="ai-name">Nombre</label><input type="text" id="ai-name" class="input" maxlength="100" required></div>
                <div class="field"><label for="ai-mode">Se registra con</label>
                    <select id="ai-mode" class="input">${MODES.map((m) => `<option value="${m.key}">${m.label}</option>`).join('')}</select>
                </div>
                <div class="grid-2">
                    <div class="field"><label for="ai-effort">Esfuerzo</label>
                        <select id="ai-effort" class="input">${EFFORTS.map((e, i) => `<option value="${e.met}" ${i === 1 ? 'selected' : ''}>${e.label}</option>`).join('')}</select>
                    </div>
                    <div class="field"><label for="ai-min">Minutos</label><input type="number" id="ai-min" class="input" min="1" max="600" value="10" required></div>
                </div>
                <div class="field"><label for="ai-vol">Volumen</label><input type="text" id="ai-vol" class="input" maxlength="50" placeholder="Ej: 3 × 10-12 o 20 min"></div>
                <button type="submit" class="btn">Crear y agregar</button>
                <div class="form-error" id="ai-error"></div>
            </form>`, (body) => {
            const search = body.querySelector('#ai-search');

            function renderList() {
                const q = search.value.trim().toLowerCase();
                const list = catalog().filter((e) => !q || e.name.toLowerCase().includes(q));
                const exact = catalog().some((e) => e.name.toLowerCase() === q);
                const row = (e) => `
                    <div class="suggest-item" role="button" tabindex="0" data-name="${esc(e.name)}">
                        <span class="s-name">${esc(e.name)}</span>
                        <span class="s-meta">${effortOf(e.met).label} · ${e.minutes} min${e.custom ? ` <span class="s-del" data-del="${e.id}" title="Borrar ejercicio">✕</span>` : ''}</span>
                    </div>`;
                const custom = list.filter((e) => e.custom);
                const fixed = list.filter((e) => !e.custom);
                body.querySelector('#ai-list').innerHTML =
                    (custom.length ? `<span class="section-label">Tus ejercicios</span>${custom.map(row).join('')}` : '') +
                    (fixed.length ? `<span class="section-label">De la rutina</span>${fixed.map(row).join('')}` : '') +
                    (q && !exact ? `<div class="suggest-item" role="button" tabindex="0" data-create="${esc(search.value.trim())}"><span class="s-name">Crear «${esc(search.value.trim())}»</span><span class="s-meta">nuevo</span></div>` : '') ||
                    '<div class="empty">Sin resultados.</div>';
            }

            function showCreate(name) {
                body.querySelector('#ai-picked').innerHTML = '';
                body.querySelector('#ai-create').classList.remove('hidden');
                body.querySelector('#ai-new').classList.add('hidden');
                body.querySelector('#ai-name').value = name || '';
                body.querySelector(name ? '#ai-min' : '#ai-name').focus();
            }

            function pick(name) {
                const ex = findEx(name);
                body.querySelector('#ai-create').classList.add('hidden');
                body.querySelector('#ai-new').classList.remove('hidden');
                body.querySelector('#ai-picked').innerHTML = `
                    <form class="picked" id="ai-pick-form">
                        <span class="picked-name">${esc(ex.name)}</span>
                        <div class="grid-2">
                            <div class="field"><label for="ap-vol">Volumen</label><input type="text" id="ap-vol" class="input" maxlength="50" value="${esc(ex.volume)}"></div>
                            <div class="field"><label for="ap-min">Minutos</label><input type="number" id="ap-min" class="input" min="0" max="600" value="${ex.minutes}"></div>
                        </div>
                        <button type="submit" class="btn">Agregar al día</button>
                    </form>`;
                body.querySelector('#ai-pick-form').addEventListener('submit', (e) => {
                    e.preventDefault();
                    addItem(makeItem(ex, body.querySelector('#ap-vol').value.trim(), Number(body.querySelector('#ap-min').value) || 0));
                });
                body.querySelector('#ap-vol').focus();
            }

            search.addEventListener('input', renderList);
            body.querySelector('#ai-new').addEventListener('click', () => showCreate(search.value.trim()));
            body.querySelector('#ai-list').addEventListener('click', async (e) => {
                const del = e.target.closest('[data-del]');
                if (del) {
                    if (!confirm('¿Borrar este ejercicio de tu lista? Los días ya guardados no cambian.')) return;
                    try {
                        await api(urls.exerciseDelete + del.dataset.del, {});
                        cycle.custom_exercises = cycle.custom_exercises.filter((x) => String(x.id) !== del.dataset.del);
                        renderList();
                    } catch (err) { toast(err.message, true); }
                    return;
                }
                const item = e.target.closest('.suggest-item');
                if (!item) return;
                if (item.dataset.create !== undefined) showCreate(item.dataset.create);
                else pick(item.dataset.name);
            });
            body.querySelector('#ai-list').addEventListener('keydown', (e) => {
                if (e.key === 'Enter' && e.target.classList.contains('suggest-item')) e.target.click();
            });
            body.querySelector('#ai-create').addEventListener('submit', async (e) => {
                e.preventDefault();
                const payload = {
                    name: body.querySelector('#ai-name').value.trim(),
                    mode: body.querySelector('#ai-mode').value,
                    met: Number(body.querySelector('#ai-effort').value),
                    minutes: Number(body.querySelector('#ai-min').value),
                    volume: body.querySelector('#ai-vol').value.trim(),
                };
                try {
                    const res = await api(urls.exercise, payload);
                    cycle.custom_exercises.push(res.exercise);
                    const ex = res.exercise;
                    addItem(makeItem(ex, ex.volume, ex.minutes));
                } catch (err) { body.querySelector('#ai-error').textContent = err.message; }
            });
            renderList();
            search.focus();
        });
    }

    async function addItem(item) {
        const items = itemsFor(day.session, selected).concat([item]);
        closeSheet();
        await saveSession(selected, { items }, `Agregado: ${item.name}`);
    }

    // Perfil para el gasto base: sexo, año de nacimiento y altura (el peso sale de Pesos).
    function openProfile() {
        const p = cycle.profile || {};
        const year = new Date().getFullYear();
        openSheet('Gasto base diario', `
            <p class="muted">Son las calorías que gastás en un día sin entrenar: metabolismo basal (fórmula de Mifflin-St Jeor) × ${fmtNum(ACTIVITY_FACTOR)} por la vida diaria. Usa tu último peso registrado (${fmtKg(bodyWeight())} kg). Sin estos datos se estima en ${BASE_KCAL_PER_KG} kcal por kg.</p>
            <form class="picked" id="pf-form" autocomplete="off">
                <div class="field"><label for="pf-sex">Sexo</label>
                    <select id="pf-sex" class="input">
                        <option value="">Sin indicar</option>
                        <option value="M" ${p.sex === 'M' ? 'selected' : ''}>Hombre</option>
                        <option value="F" ${p.sex === 'F' ? 'selected' : ''}>Mujer</option>
                    </select></div>
                <div class="grid-2">
                    <div class="field"><label for="pf-year">Año de nacimiento</label><input type="number" id="pf-year" class="input" min="${year - 110}" max="${year - 10}" inputmode="numeric" value="${p.birth_year ?? ''}"></div>
                    <div class="field"><label for="pf-height">Altura (cm)</label><input type="number" id="pf-height" class="input" min="100" max="250" inputmode="numeric" value="${p.height_cm ?? ''}"></div>
                </div>
                <div class="ie-preview" id="pf-preview"></div>
                <button type="submit" class="btn">Guardar</button>
                <div class="form-error" id="pf-error"></div>
            </form>`, (body) => {
            const q = (sel) => body.querySelector(sel);
            const read = () => ({ sex: q('#pf-sex').value, birth_year: numOrNull(q('#pf-year').value), height_cm: numOrNull(q('#pf-height').value) });
            const preview = () => {
                const saved = cycle.profile;
                cycle.profile = read();
                const b = baseBurn();
                cycle.profile = saved;
                q('#pf-preview').innerHTML = `Gasto base ≈ <b>${fmtNum(Math.round(b.kcal), 0)}</b> kcal/día${b.exact ? '' : ' (estimado: completá los tres datos)'}`;
            };
            body.addEventListener('input', preview);
            preview();
            q('#pf-form').addEventListener('submit', async (e) => {
                e.preventDefault();
                try {
                    const res = await api(urls.profile, read());
                    cycle.profile = res.profile;
                    closeSheet();
                    toast('Perfil guardado');
                    renderWeek();
                    if (day) renderFood();
                } catch (err) { q('#pf-error').textContent = err.message; }
            });
        });
    }
    document.addEventListener('click', (e) => { if (e.target.closest('[data-profile]')) openProfile(); });

    // Registra el peso del día elegido (el mismo registro que la pestaña Pesos).
    function openBodyWeight() {
        const own = cycle.body_weights.find((w) => w.date === selected);
        openSheet('Tu peso corporal', `
            <p class="muted">Se usa para estimar las calorías: kcal ≈ (esfuerzo en MET − 1) × 3,5 × kg ÷ 200 × minutos. Queda en tu historial de Pesos.</p>
            <form class="picked" id="bw-form">
                <div class="field"><label for="bw-kg">Peso del ${esc(fmtShort(selected))} (kg)</label>
                    <input type="number" id="bw-kg" class="input" min="25" max="400" step="0.1" inputmode="decimal" value="${weightEntryFor(selected) ? bodyWeight() : ''}" required></div>
                <button type="submit" class="btn">Guardar</button>
                <div class="form-error" id="bw-error"></div>
            </form>`, (body) => {
            body.querySelector('#bw-kg').focus();
            body.querySelector('#bw-form').addEventListener('submit', async (e) => {
                e.preventDefault();
                try {
                    await api(urls.weight, { date: selected, weight_kg: body.querySelector('#bw-kg').value, notes: own ? own.notes : '' });
                    closeSheet();
                    toast('Peso guardado');
                    await refresh();
                } catch (err) { body.querySelector('#bw-error').textContent = err.message; }
            });
        });
    }

    async function saveSession(date, fields, msg) {
        try {
            const res = await api(urls.session, { date, ...fields });
            if (date === selected && day) { day.session = res.session; renderSession(); renderFood(); }
            toast(msg || 'Guardado');
            await refresh();
            return res.session;
        } catch (err) { toast(err.message, true); return null; }
    }

    // ---------- Comidas ----------
    const foods = () => (cycle ? cycle.custom_foods : []).concat(cfg.foods);

    function renderFood() {
        const meals = day.meals;
        const s = day.session;
        const known = meals.filter((m) => m.kcal !== null);
        const eaten = known.reduce((a, m) => a + m.kcal, 0);
        const burned = Math.round(totals(itemsFor(s, selected)).kcal);
        const withProtein = meals.filter((m) => m.protein).length;
        $('#food-summary').innerHTML = `
            <div class="food-stats">
                <div><b>${known.length ? eaten : '—'}</b><span>kcal comidas</span></div>
                <div><b>${meals.length ? `${withProtein}/${meals.length}` : '—'}</b><span>con proteína</span></div>
                <div><b>≈ ${burned}</b><span>kcal ${s.done ? 'entrenando' : 'previstas'}</span></div>
            </div>
            <div class="water">
                <div><b>Agua</b><div class="glasses">${'●'.repeat(Math.min(s.water, WATER_GOAL))}${'○'.repeat(Math.max(0, WATER_GOAL - s.water))}${s.water > WATER_GOAL ? ` +${s.water - WATER_GOAL}` : ''}</div></div>
                <div class="water-ctrl">
                    <button type="button" class="round-btn" id="water-minus" aria-label="Un vaso menos">−</button>
                    <b>${s.water} ${s.water === 1 ? 'vaso' : 'vasos'}</b>
                    <button type="button" class="round-btn" id="water-plus" aria-label="Un vaso más">+</button>
                </div>
            </div>
            ${dayBalanceHtml(selected, eaten, known.length, s.done, burned)}
            <span class="muted">Proteína en cada comida y suficiente agua (≈ ${WATER_GOAL} vasos).</span>`;

        const labels = Object.fromEntries(cfg.mealTypes);
        const groups = cfg.mealTypes.map(([key]) => [key, meals.filter((m) => m.meal_type === key)]).filter(([, list]) => list.length);
        $('#meals-list').innerHTML = groups.length ? groups.map(([key, list]) => `
            <div class="meal-group">
                <h3>${esc(labels[key])}</h3>
                ${list.map((m) => `
                <div class="meal-item">
                    <span class="meal-desc">${esc(m.description)}${m.portions !== 1 ? ` <small>× ${fmtNum(m.portions, 2)}</small>` : ''}</span>
                    <span class="meal-kcal">${m.kcal !== null ? `${m.kcal} kcal` : ''}</span>
                    <span class="meal-meta">${m.protein ? '<span class="protein-tag">Con proteína</span>' : 'Sin proteína'}</span>
                    <button type="button" class="w-del" data-meal="${m.id}">Borrar</button>
                </div>`).join('')}
            </div>`).join('') : '<div class="empty">Todavía no registraste comidas este día.</div>';
    }

    $('#food-summary').addEventListener('click', (e) => {
        const water = day.session.water;
        if (e.target.id === 'water-plus') saveSession(selected, { water: water + 1 }, 'Agua +1');
        if (e.target.id === 'water-minus' && water > 0) saveSession(selected, { water: water - 1 }, 'Agua −1');
    });

    // Buscador de comidas: sugiere las propias y las comunes; una nueva se guarda al registrarla.
    function renderFoodSuggest() {
        const input = $('#m-desc');
        const box = $('#food-suggest');
        const q = input.value.trim().toLowerCase();
        const exact = foods().find((f) => f.name.toLowerCase() === q);
        const list = foods().filter((f) => !q || f.name.toLowerCase().includes(q)).slice(0, 8);
        const row = (f) => `
            <div class="suggest-item" role="option" tabindex="0" data-food="${esc(f.name)}">
                <span class="s-name">${esc(f.name)}</span>
                <span class="s-meta">${f.kcal !== null ? `${f.kcal} kcal` : 's/kcal'}${f.protein ? ' · P' : ''}${f.custom ? ` <span class="s-del" data-del-food="${f.id}" title="Borrar de tu lista">✕</span>` : ''}</span>
            </div>`;
        const html = list.map(row).join('') +
            (q && !exact && !list.some((f) => f.name.toLowerCase().startsWith(q)) ? `<div class="suggest-new">«${esc(input.value.trim())}» es nueva: completá las kcal y queda guardada.</div>` : '');
        box.innerHTML = html;
        const show = document.activeElement === input && !!html && !(exact && list.length === 1);
        box.classList.toggle('hidden', !show);
        input.setAttribute('aria-expanded', String(show));
    }

    function pickFood(name) {
        const f = foods().find((x) => x.name === name);
        if (!f) return;
        $('#m-desc').value = f.name;
        $('#m-kcal').value = f.kcal ?? '';
        $('#m-protein').checked = !!f.protein;
        $('#food-suggest').classList.add('hidden');
        updateMealTotal();
        $('#m-portions').focus();
    }

    function updateMealTotal() {
        const kcal = numOrNull($('#m-kcal').value);
        const portions = numOrNull($('#m-portions').value) || 1;
        $('#m-total').textContent = kcal !== null && portions !== 1 ? `Total ≈ ${Math.round(kcal * portions)} kcal` : '';
    }

    $('#m-desc').addEventListener('input', () => {
        const f = foods().find((x) => x.name.toLowerCase() === $('#m-desc').value.trim().toLowerCase());
        if (f) { $('#m-kcal').value = f.kcal ?? ''; $('#m-protein').checked = !!f.protein; updateMealTotal(); }
        renderFoodSuggest();
    });
    $('#m-desc').addEventListener('focus', renderFoodSuggest);
    $('#m-desc').addEventListener('blur', () => setTimeout(() => $('#food-suggest').classList.add('hidden'), 150));
    $('#m-kcal').addEventListener('input', updateMealTotal);
    $('#m-portions').addEventListener('input', updateMealTotal);
    $('#food-suggest').addEventListener('mousedown', (e) => e.preventDefault()); // no perder el foco al tocar
    $('#food-suggest').addEventListener('click', async (e) => {
        const del = e.target.closest('[data-del-food]');
        if (del) {
            if (!confirm('¿Borrar esta comida de tu lista? Lo ya registrado no cambia.')) return;
            try {
                await api(urls.foodDelete + del.dataset.delFood, {});
                cycle.custom_foods = cycle.custom_foods.filter((f) => String(f.id) !== del.dataset.delFood);
                renderFoodSuggest();
            } catch (err) { toast(err.message, true); }
            return;
        }
        const item = e.target.closest('[data-food]');
        if (item) pickFood(item.dataset.food);
    });
    $('#food-suggest').addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && e.target.dataset.food) { e.preventDefault(); pickFood(e.target.dataset.food); }
    });

    $('#meal-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        $('#m-error').textContent = '';
        try {
            const res = await api(urls.meal, {
                date: selected,
                meal_type: $('#m-type').value,
                description: $('#m-desc').value.trim(),
                kcal: $('#m-kcal').value,
                portions: $('#m-portions').value || 1,
                protein: $('#m-protein').checked,
            });
            if (res.food) {
                cycle.custom_foods = cycle.custom_foods.filter((f) => f.id !== res.food.id).concat([res.food])
                    .sort((a, b) => a.name.localeCompare(b.name, 'es'));
            }
            $('#m-desc').value = '';
            $('#m-kcal').value = '';
            $('#m-portions').value = 1;
            $('#m-protein').checked = false;
            updateMealTotal();
            toast(res.food ? 'Comida registrada y guardada en tu lista' : 'Comida registrada');
            await Promise.all([loadDay(), loadWeek()]);
        } catch (err) { $('#m-error').textContent = err.message; }
    });

    $('#meals-list').addEventListener('click', async (e) => {
        const btn = e.target.closest('[data-meal]');
        if (!btn || !confirm('¿Borrar esta comida?')) return;
        try {
            await api(urls.mealDelete + btn.dataset.meal, {});
            toast('Comida borrada');
            await Promise.all([loadDay(), loadWeek()]);
        } catch (err) { toast(err.message, true); }
    });

    // Sugerir el tipo de comida según la hora.
    function guessMealType() {
        const h = new Date().getHours();
        return h < 11 ? 'desayuno' : h < 15 ? 'almuerzo' : h < 19 ? 'merienda' : 'cena';
    }

    // ---------- Pesos (peso corporal) ----------
    // Línea de evolución en SVG (registros en orden cronológico).
    function weightChart(asc) {
        if (asc.length < 2) return '';
        const W = 320, H = 110, P = 8;
        const kg = asc.map((w) => w.weight_kg);
        const min = Math.min(...kg), max = Math.max(...kg);
        const span = max - min || 1;
        const t0 = parseIso(asc[0].date);
        const tspan = (parseIso(asc[asc.length - 1].date) - t0) || 1;
        const pts = asc.map((w) => [
            P + ((parseIso(w.date) - t0) / tspan) * (W - 2 * P),
            P + (1 - (w.weight_kg - min) / span) * (H - 2 * P),
        ]);
        const line = pts.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ');
        return `
            <div class="w-chart">
                <svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Evolución del peso">
                    <polyline points="${line}" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
                    ${pts.map(([x, y]) => `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3"/>`).join('')}
                </svg>
                <div class="w-chart-axis"><span>${fmtShort(asc[0].date)}</span><span>${fmtKg(min)} – ${fmtKg(max)} kg</span><span>${fmtShort(asc[asc.length - 1].date)}</span></div>
            </div>`;
    }

    function trendClass(now, before) {
        return now < before ? 'down' : now > before ? 'up' : '';
    }

    function renderWeights() {
        const list = cycle.body_weights; // del más nuevo al más viejo
        if (list.length) {
            const last = list[0];
            const prev = list[1];
            const first = list[list.length - 1];
            $('#weight-now').innerHTML = `
                <div class="summary">
                    <div><b>${fmtKg(last.weight_kg)} kg</b><span>Actual · ${fmtShort(last.date)}</span></div>
                    <div><b class="${prev ? trendClass(last.weight_kg, prev.weight_kg) : ''}">${prev ? `${fmtDiff(last.weight_kg - prev.weight_kg)} kg` : '—'}</b><span>${prev ? `Desde el último · ${fmtShort(prev.date)}` : 'Desde el último'}</span></div>
                    <div><b class="${prev ? trendClass(last.weight_kg, first.weight_kg) : ''}">${prev ? `${fmtDiff(last.weight_kg - first.weight_kg)} kg` : '—'}</b><span>${prev ? `Desde el inicio · ${fmtShort(first.date)}` : 'Desde el inicio'}</span></div>
                </div>`;
        } else {
            $('#weight-now').innerHTML = '<div class="empty">Registrá tu peso para ver cómo evoluciona.</div>';
        }
        $('#weights-chart').innerHTML = weightChart(list.slice(0, 60).reverse());

        $('#weights-list').innerHTML = list.length ? list.map((w, i) => {
            const prev = list[i + 1];
            return `
            <div class="w-item">
                <span class="w-main">${esc(cap(fmtLong(w.date)))}</span>
                <span class="w-kg">${fmtKg(w.weight_kg)} kg</span>
                <span class="w-meta">${prev ? `${fmtDiff(w.weight_kg - prev.weight_kg)} kg vs. ${fmtShort(prev.date)}` : 'Primer registro'}${w.notes ? ` · ${esc(w.notes)}` : ''}</span>
                <button type="button" class="w-del" data-id="${w.id}">Borrar</button>
            </div>`;
        }).join('') : '<div class="empty">Todavía no registraste tu peso.</div>';
        updateWeightHint();
    }

    // Avisa si la fecha elegida ya tiene un registro (se va a reemplazar).
    function updateWeightHint() {
        const existing = cycle && cycle.body_weights.find((w) => w.date === $('#w-date').value);
        $('#w-hint').textContent = existing
            ? `Ese día ya registraste ${fmtKg(existing.weight_kg)} kg: al guardar se reemplaza.`
            : 'Un registro por día. El último peso se usa para estimar las calorías.';
    }
    $('#w-date').addEventListener('change', updateWeightHint);

    $('#weight-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        $('#w-error').textContent = '';
        try {
            const res = await api(urls.weight, {
                date: $('#w-date').value,
                weight_kg: $('#w-weight').value,
                notes: $('#w-notes').value.trim(),
            });
            $('#w-weight').value = '';
            $('#w-notes').value = '';
            toast(res.created ? 'Peso registrado' : 'Peso actualizado');
            await refresh();
        } catch (err) { $('#w-error').textContent = err.message; }
    });

    $('#weights-list').addEventListener('click', async (e) => {
        const btn = e.target.closest('.w-del');
        if (!btn || !confirm('¿Borrar este registro?')) return;
        try {
            await api(urls.weightDelete + btn.dataset.id, {});
            toast('Registro borrado');
            await refresh();
        } catch (err) { toast(err.message, true); }
    });

    // ---------- carga ----------
    async function loadData() {
        cycle = await api(`${urls.data}?date=${todayIso()}`);
        renderWeights();
        renderWeekNav();
        renderWeek();
        if (day) { renderDayNav(); renderSession(); renderFood(); }
    }

    async function loadDay() {
        const req = ++dayReq;
        const data = await api(`${urls.day}?date=${selected}`);
        if (req !== dayReq) return; // llegó una respuesta vieja
        day = data;
        renderSession();
        renderFood();
    }

    async function loadWeek() {
        const req = ++weekReq;
        const span = view === 'month' ? 'month' : 'week'; // el día sale de su semana
        const data = await api(`${urls.week}?date=${anchor}&span=${span}`);
        if (req !== weekReq) return;
        week = { ...data, span };
        renderWeek();
    }

    const refresh = () => Promise.all([loadData(), loadWeek()]);

    selected = todayIso();
    anchor = selected;
    try { const v = localStorage.getItem('vivir_view'); if (VIEWS.includes(v)) view = v; } catch (e) { /* sin storage */ }
    $('#w-date').value = selected;
    $('#m-type').value = guessMealType();
    try { const t = localStorage.getItem('vivir_tab'); showTab(TABS.includes(t) ? t : 'inicio'); } catch (e) { showTab('inicio'); }
    loadData()
        .then(() => { renderDayNav(); return Promise.all([loadDay(), loadWeek()]); })
        .catch((err) => toast(err.message, true));
})();
