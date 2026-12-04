from django.contrib import admin
from .models import Verb, PlayLog

admin.site.register(Verb)
admin.site.register(PlayLog)

from .models import VivirPlan, VivirSession, VivirBodyWeight, VivirExercise, VivirMeal, VivirFood, VivirRoutine
admin.site.register(VivirPlan)
admin.site.register(VivirSession)
admin.site.register(VivirBodyWeight)
admin.site.register(VivirExercise)
admin.site.register(VivirMeal)
admin.site.register(VivirFood)
admin.site.register(VivirRoutine)

from .models import McpAccessLog, McpClient, McpToken


@admin.register(McpAccessLog)
class McpAccessLogAdmin(admin.ModelAdmin):
    list_display = ('created', 'event', 'tool', 'user', 'ok', 'ip', 'duration_ms', 'detail')
    list_filter = ('event', 'ok', 'tool', 'user')
    search_fields = ('detail', 'client_id', 'ip', 'user_agent')
    readonly_fields = [f.name for f in McpAccessLog._meta.fields]


@admin.register(McpClient)
class McpClientAdmin(admin.ModelAdmin):
    list_display = ('name', 'client_id', 'created')


@admin.register(McpToken)
class McpTokenAdmin(admin.ModelAdmin):
    list_display = ('kind', 'user', 'client_id', 'expires_at', 'created')
    list_filter = ('kind', 'user')
    exclude = ('token_hash',)
