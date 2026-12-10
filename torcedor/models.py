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
