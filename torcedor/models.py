from django.db import models


class ResultSubmission(models.Model):
    """Una partida reportada por una instalación. Solo sirve para deduplicar: guarda el hash
    del install_id (nunca el id), y se purga a los TORCEDOR['SUBMISSION_RETENTION_DAYS']."""
    install_hash = models.CharField(max_length=64)
    date = models.DateField()
    game = models.CharField(max_length=32)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['install_hash', 'date', 'game'], name='torcedor_unique_submission'),
        ]
        indexes = [models.Index(fields=['created_at'])]


class DailyClubStat(models.Model):
    """Agregado por día, juego y club. attempts_sum suma los intentos de las partidas resueltas
    (promedio = attempts_sum / solved)."""
    date = models.DateField()
    game = models.CharField(max_length=32)
    club = models.CharField(max_length=40)
    plays = models.PositiveIntegerField(default=0)
    solved = models.PositiveIntegerField(default=0)
    attempts_sum = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['date', 'game', 'club'], name='torcedor_unique_daily_stat'),
        ]

    def __str__(self):
        return f'{self.date} {self.game} {self.club}: {self.solved}/{self.plays}'
