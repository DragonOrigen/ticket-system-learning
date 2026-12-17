"""Expediente seg–sáb, 8h–21h: 1 dia útil passa de 10 h para 13 h.

Converte as metas "em dias" que ainda estão no valor sugerido antigo. Metas já ajustadas à mão ficam como estão.
"""
from django.db import migrations

DAY = 13 * 60
OLD_TO_NEW = {
    "alta": ((240, 600), (240, DAY)),
    "media": ((600, 1800), (DAY, 3 * DAY)),
    "baixa": ((1200, 3000), (2 * DAY, 5 * DAY)),
}


def forwards(apps, schema_editor):
    Policy = apps.get_model("tickets", "SLAPolicy")
    for priority, (old, new) in OLD_TO_NEW.items():
        Policy.objects.filter(priority=priority, response_minutes=old[0], resolution_minutes=old[1]).update(
            response_minutes=new[0], resolution_minutes=new[1])


def backwards(apps, schema_editor):
    Policy = apps.get_model("tickets", "SLAPolicy")
    for priority, (old, new) in OLD_TO_NEW.items():
        Policy.objects.filter(priority=priority, response_minutes=new[0], resolution_minutes=new[1]).update(
            response_minutes=old[0], resolution_minutes=old[1])


class Migration(migrations.Migration):
    dependencies = [("tickets", "0010_sla_dados_iniciais")]
    operations = [migrations.RunPython(forwards, backwards)]
