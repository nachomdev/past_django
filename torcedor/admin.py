from django import forms
from django.contrib import admin

from . import legends
from .models import BestScore, DailyClubStat, LegendClub, LegendLevel


class LevelsFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        levels = [f.cleaned_data['level'] for f in self.forms
                  if f.cleaned_data and not f.cleaned_data.get('DELETE')]
        if sorted(levels) != list(range(1, legends.LEVELS + 1)):
            raise forms.ValidationError(
                f'Tiene que haber un jugador por nivel, del 1 al {legends.LEVELS} (el {legends.LEVELS} es la Lenda secreta).')


class LegendLevelForm(forms.ModelForm):
    class Meta:
        model = LegendLevel
        fields = ('level', 'name', 'full_name', 'title', 'cap')
        widgets = {
            'level': forms.NumberInput(attrs={'style': 'width: 4em'}),
            'name': forms.TextInput(attrs={'size': 16}),
            'full_name': forms.TextInput(attrs={'size': 22}),
            'title': forms.TextInput(attrs={'size': 12}),
        }


class LegendLevelInline(admin.TabularInline):
    model = LegendLevel
    form = LegendLevelForm
    formset = LevelsFormSet
    fields = ('level', 'name', 'full_name', 'title', 'cap')
    extra = 0
    max_num = legends.LEVELS


@admin.register(LegendClub)
class LegendClubAdmin(admin.ModelAdmin):
    """Jugadores y etiquetas de cada nivel. La app los toma al abrirse (como mucho media hora después)."""
    list_display = ('name', 'slug', 'app', 'lenda')
    list_filter = ('app',)
    search_fields = ('name', 'slug', 'levels__name')
    inlines = [LegendLevelInline]

    @admin.display(description='Lenda (nivel 14)')
    def lenda(self, obj):
        top = obj.levels.filter(level=legends.LEVELS).first()
        return top.name if top else '—'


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
