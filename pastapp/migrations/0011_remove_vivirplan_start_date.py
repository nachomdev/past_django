from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('pastapp', '0010_vivir_profile_sets'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='vivirplan',
            name='start_date',
        ),
    ]
