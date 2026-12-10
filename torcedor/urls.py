# torcedor/urls.py (montado en /torcedor/ desde past_django/urls.py; /app-ads.txt va en la raíz)

from django.urls import path

from . import views

urlpatterns = [
    path('config.json', views.config_json, name='torcedor_config'),
    path('squads.json', views.squads_json, name='torcedor_squads'),
    path('legends.json', views.legends_json, name='torcedor_legends'),
    path('api/result', views.api_result, name='torcedor_result'),
    path('api/ranking', views.api_ranking, name='torcedor_ranking'),
    path('privacidade', views.privacidade, name='torcedor_privacidade'),
    path('termos', views.termos, name='torcedor_termos'),
]
