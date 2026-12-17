"""Políticas de SLA sugeridas e prazos para os tickets que já estavam abertos.

Tickets abertos antes da atualização começam a contar o SLA a partir do momento da migração
(não seria justo marcá-los como violados retroativamente). Tickets concluídos ficam sem SLA.
"""
from django.db import migrations
from django.utils import timezone

SUPPORT = ("hardware", "suporte", "falha_software")
CLOSED = ("resolvido", "fechado")
DEFAULTS = {"critica": (60, 240), "alta": (240, 600), "media": (600, 1800), "baixa": (1200, 3000)}


def forwards(apps, schema_editor):
    from tickets.business_time import add_business_minutes, end_of_day
    Policy = apps.get_model("tickets", "SLAPolicy")
    Ticket = apps.get_model("tickets", "Ticket")
    for priority, (response, resolution) in DEFAULTS.items():
        Policy.objects.get_or_create(priority=priority, defaults={
            "response_minutes": response, "resolution_minutes": resolution})
    policies = {p.priority: p for p in Policy.objects.all()}
    now = timezone.now()
    for ticket in Ticket.objects.filter(deleted_at__isnull=True).exclude(status__in=CLOSED):
        ticket.sla_start = now
        manual = end_of_day(ticket.due_date) if ticket.due_date else None
        policy = policies.get(ticket.urgency) if ticket.category in SUPPORT else None
        if policy:
            ticket.response_due_at = add_business_minutes(now, policy.response_minutes, holidays=set())
            ticket.resolution_due_at = manual or add_business_minutes(now, policy.resolution_minutes, holidays=set())
        else:
            ticket.resolution_due_at = manual
        if ticket.status != "novo":
            ticket.first_response_at = now
        if ticket.status == "aguardando":
            ticket.sla_paused_since = now
        ticket.save(update_fields=["sla_start", "response_due_at", "resolution_due_at",
                                   "first_response_at", "sla_paused_since"])


class Migration(migrations.Migration):
    dependencies = [("tickets", "0009_sla_e_tarefas_semanais")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
