from django.contrib import admin

from .models import DailyClubStat


@admin.register(DailyClubStat)
class DailyClubStatAdmin(admin.ModelAdmin):
    list_display = ('date', 'game', 'club', 'plays', 'solved', 'attempts_sum')
    list_filter = ('game', 'club')
    date_hierarchy = 'date'
