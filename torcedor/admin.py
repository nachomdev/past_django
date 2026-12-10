from django.contrib import admin

from .models import BestScore, DailyClubStat


@admin.register(BestScore)
class BestScoreAdmin(admin.ModelAdmin):
    list_display = ('club', 'score', 'level', 'updated_at')
    list_filter = ('club',)
    ordering = ('-score',)


@admin.register(DailyClubStat)
class DailyClubStatAdmin(admin.ModelAdmin):
    list_display = ('date', 'game', 'club', 'plays', 'solved', 'attempts_sum')
    list_filter = ('game', 'club')
    date_hierarchy = 'date'
