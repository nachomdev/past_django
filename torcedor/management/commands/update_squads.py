"""Actualiza squads.json (planteles para "Quem é?") desde la Wikipedia en portugués + Wikidata.

Uso: python manage.py update_squads [--dry-run] [--club flamengo ...] [--output ruta]
Pensado para correr semanalmente (deploy/systemd/torcedor-squads.timer).
"""

import datetime
import logging
import time
import urllib.parse

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from torcedor import conf, ptwiki, squads
from torcedor.models import BestScore, ResultSubmission

logger = logging.getLogger('torcedor')

# Si los editores no tocan la plantilla hace más que esto, se avisa en la tabla (no la rechaza).
STALE_DAYS = 120


class Command(BaseCommand):
    help = 'Baja los planteles de la pt.wikipedia ("Elenco atual"), los completa con Wikidata y publica squads.json.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='consulta e imprime, sin escribir')
        parser.add_argument('--club', action='append', help='solo este slug (repetible); el resto conserva lo previo')
        parser.add_argument('--output', help='ruta de squads.json (default: TORCEDOR_DATA_DIR/squads.json)')
        parser.add_argument('--pause', type=float, default=1.0, help='segundos entre clubes')

    def handle(self, *args, **opts):
        output = opts['output'] or settings.TORCEDOR_DATA_DIR / 'squads.json'
        clubs = conf.load_config()['clubs']
        only = set(opts['club'] or [])
        unknown = only - {c['slug'] for c in clubs}
        if unknown:
            raise CommandError(f'clubes desconocidos: {", ".join(sorted(unknown))}')
        todo = [c for c in clubs if not only or c['slug'] in only]

        ua = conf.setting('USER_AGENT')
        previous = squads.read_json(output)
        try:
            titles = ptwiki.club_titles([c['qid'] for c in todo], ua)
        except Exception as exc:  # noqa: BLE001
            raise CommandError(f'no se pudieron leer los títulos de Wikidata: {exc}') from exc

        fetched = {}
        for i, club in enumerate(todo):
            if i and opts['pause']:
                time.sleep(opts['pause'])
            try:
                fetched[club['slug']] = self.fetch_club(club, titles, ua)
            except Exception as exc:  # noqa: BLE001 - un club caído no frena a los demás
                logger.warning('update_squads: %s falló: %s', club['slug'], exc)
                fetched[club['slug']] = exc

        now_iso = timezone.now().replace(microsecond=0).isoformat()
        doc, report = squads.merge_squads(clubs, fetched, previous, now_iso)
        if only:  # los no pedidos no son fallas: conservan lo previo
            report = [r for r in report if r['slug'] in only]

        self.print_table(report)
        for r in report:
            if r['status'] != 'OK':
                logger.warning('update_squads: %s %s (%s)', r['slug'], r['status'], r['reason'])

        if not any(r['status'] == 'OK' for r in report):
            raise CommandError('ningún club pasó el sanity check: no se escribe squads.json')
        if opts['dry_run']:
            self.stdout.write('dry-run: no se escribió nada')
            return
        squads.write_atomic(output, doc)
        self.stdout.write(self.style.SUCCESS(f'squads.json escrito en {output}'))

        # Mantenimiento cero: la dedupe solo necesita los últimos días.
        cutoff = timezone.now() - datetime.timedelta(days=conf.setting('SUBMISSION_RETENTION_DAYS'))
        deleted, _ = ResultSubmission.objects.filter(created_at__lt=cutoff).delete()
        if deleted:
            self.stdout.write(f'purgados {deleted} envíos viejos de la dedupe')
        cutoff = timezone.now() - datetime.timedelta(days=conf.setting('RECORD_RETENTION_DAYS'))
        BestScore.objects.filter(updated_at__lt=cutoff).delete()

    def fetch_club(self, club, titles, ua):
        title = titles.get(club['qid'])
        if not title:
            raise LookupError(f'{club["qid"]} no tiene artículo en pt.wikipedia')
        players, updated, source = ptwiki.fetch_squad(title, club['name'], ua, squads.MIN_PLAYERS)
        rows, qids = [], {}
        try:  # completar con Wikidata es opcional: sin eso el plantel igual sirve
            qids = ptwiki.title_qids([p['wiki_title'] for p in players], ua)
            values = ' '.join(f'wd:{q}' for q in sorted(set(qids.values())))
            if values:
                rows = squads.run_sparql(ptwiki.ENRICH_QUERY % values, ua)
        except Exception as exc:  # noqa: BLE001
            logger.warning('update_squads: %s sin datos de Wikidata: %s', club['slug'], exc)
        return {
            'players': ptwiki.enrich(players, qids, rows),
            'source': 'https://pt.wikipedia.org/wiki/' + urllib.parse.quote(source.replace(' ', '_')),
            'source_updated': updated.isoformat() if updated else None,
        }

    def print_table(self, report):
        today = conf.today_sp()
        head = (f"{'club':<14} {'estado':<8} {'jug':>4} {'prev':>4} {'nro%':>5} {'pos%':>5} {'qid%':>5} "
                f"{'nac%':>5} {'nat%':>5} {'foto%':>5} {'atualiz.':>10} {'edad':>5}  motivo")
        self.stdout.write(head)
        self.stdout.write('-' * len(head))
        for r in report:
            p = r['players']
            age = squads.median_age(p, today)
            upd = r.get('source_updated')
            reason = r['reason']
            if upd and (today - datetime.date.fromisoformat(upd)).days > STALE_DAYS:
                reason += f' · plantilla sin tocar hace {(today - datetime.date.fromisoformat(upd)).days} días'
            elif r['status'] == 'OK' and not upd:
                reason += ' · sin fecha de actualización'
            self.stdout.write(
                f"{r['slug']:<14} {r['status']:<8} {r['count'] if r['count'] is not None else '-':>4} {r['prev']:>4} "
                f"{squads.coverage(p, 'number'):>5} {squads.coverage(p, 'position'):>5} "
                f"{squads.coverage(p, 'qid'):>5} {squads.coverage(p, 'birth_date'):>5} "
                f"{squads.coverage(p, 'nationality'):>5} {squads.coverage(p, 'image'):>5} "
                f"{upd or '-':>10} {age if age is not None else '-':>5}  {reason}"
            )
        self.stdout.write('nro=dorsal pos=posición qid=enlazado a Wikidata nac=fecha de nacimiento '
                          'nat=nacionalidad foto=imagen atualiz.="Última atualização" de la plantilla '
                          'edad=mediana')
