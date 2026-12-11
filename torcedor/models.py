from django.db import models


class ResultSubmission(models.Model):
    """Una partida reportada por una instalación. Solo sirve para deduplicar: guarda el hash
    del install_id (nunca el id), y se purga a los TORCEDOR['SUBMISSION_RETENTION_DAYS']."""
    install_hash = models.CharField(max_length=64)
    date = models.DateField()
    game = models.CharField(max_length=32)
    # Solo Time Ideal: club y puntaje (recalculado en el servidor), para el top del día y la posición propia.
    club = models.CharField(max_length=40, blank=True, default='')
    score = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['install_hash', 'date', 'game'], name='torcedor_unique_submission'),
        ]
        indexes = [models.Index(fields=['created_at']), models.Index(fields=['date', 'game', 'score'])]


class BestScore(models.Model):
    """Ranking general: el mejor puntaje de cada instalación en el juego libre (recalculado en el
    servidor). Igual que ResultSubmission, guarda solo el hash del install_id. Se purga si no se
    actualiza en TORCEDOR['RECORD_RETENTION_DAYS']."""
    install_hash = models.CharField(max_length=64, unique=True)
    club = models.CharField(max_length=40)
    score = models.PositiveIntegerField(db_index=True)
    level = models.PositiveSmallIntegerField()
    updated_at = models.DateTimeField(db_index=True)

    def __str__(self):
        return f'{self.club}: {self.score} (nivel {self.level})'


class LegendClub(models.Model):
    """Lista de leyendas de un club para una de las apps (ver torcedor/legends.py)."""
    APP_CHOICES = [('lenda', 'Flamengo - Lenda'), ('gimnasia', 'Gimnasia - Leyenda')]
    app = models.CharField('app', max_length=20, choices=APP_CHOICES, default='lenda')
    slug = models.SlugField('club (slug)', max_length=40)
    name = models.CharField('nombre', max_length=80)

    class Meta:
        verbose_name = 'leyendas de un club'
        verbose_name_plural = 'leyendas por club'
        ordering = ['app', 'slug']
        constraints = [models.UniqueConstraint(fields=['app', 'slug'], name='torcedor_unique_legend_club')]

    def __str__(self):
        return f'{self.name} ({self.get_app_display()})'


class LegendLevel(models.Model):
    """Un nivel del juego: jugador que aparece en la ficha y su etiqueta. El 14 es la Lenda secreta."""
    club = models.ForeignKey(LegendClub, on_delete=models.CASCADE, related_name='levels')
    level = models.PositiveSmallIntegerField('nivel')
    name = models.CharField('jugador', max_length=40, help_text='Como entra en la ficha (corto).')
    full_name = models.CharField('nombre completo', max_length=80, blank=True)
    title = models.CharField('etiqueta', max_length=20)
    cap = models.BooleanField('gorra', default=False, help_text='Se lo dibuja con gorra en vez de camiseta (un DT).')

    class Meta:
        verbose_name = 'nivel'
        verbose_name_plural = 'niveles'
        ordering = ['level']
        constraints = [models.UniqueConstraint(fields=['club', 'level'], name='torcedor_unique_legend_level')]

    def __str__(self):
        return f'{self.level}. {self.name} ({self.title})'


class DailyClubStat(models.Model):
    """Agregado por día, juego y club. Quem é?: attempts_sum suma los intentos de las partidas
    resueltas (promedio = attempts_sum / solved). Time Ideal: score_sum y best_score."""
    date = models.DateField()
    game = models.CharField(max_length=32)
    club = models.CharField(max_length=40)
    plays = models.PositiveIntegerField(default=0)
    solved = models.PositiveIntegerField(default=0)
    attempts_sum = models.PositiveIntegerField(default=0)
    score_sum = models.BigIntegerField(default=0)
    best_score = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['date', 'game', 'club'], name='torcedor_unique_daily_stat'),
        ]

    def __str__(self):
        return f'{self.date} {self.game} {self.club}: {self.solved}/{self.plays}'
