"""Tarefas semanais: toda segunda-feira cada tarefa ativa ganha um ticket novo.

"Reset" semanal: a ocorrência da semana anterior que não foi concluída é fechada como
"não realizada" (missed=True, SLA de resolução violado) e a nova começa do zero.
O prazo de cada ocorrência é o fim do expediente do último dia útil da semana (sábado, 21h).
"""
from datetime import time, timedelta
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from .business_time import end_of_business_week, _aware
from .models import Ticket, RecurringTask, Event, StatusChange, CLOSED_STATUSES
from .notifications import notify_ticket


def monday_of(day):
    return day - timedelta(days=day.weekday())


def _close_missed(task, monday, now):
    closed = 0
    stale = Ticket.objects.filter(recurring_task=task, week_start__lt=monday, deleted_at__isnull=True)
    for ticket in stale.exclude(status__in=CLOSED_STATUSES):
        with transaction.atomic():
            changed = Ticket.objects.filter(pk=ticket.pk).exclude(status__in=CLOSED_STATUSES).update(
                status="fechado", missed=True, completed_at=now, resolution_breached=True,
                sla_paused_since=None, updated_at=now, version=F("version") + 1)
            if changed:
                closed += 1
                StatusChange.objects.create(ticket=ticket, author=None, from_status=ticket.status,
                                            to_status="fechado", created_at=now)
                Event.objects.create(ticket=ticket, author=None, text=(
                    f"Não realizada na semana de {ticket.week_start:%d/%m}. "
                    f"Fechada automaticamente; nova ocorrência criada para {monday:%d/%m}."))
    return closed


def create_occurrence(task, monday, now=None):
    """Cria o ticket da semana. Devolve None se já existir (idempotente)."""
    now = now or timezone.now()
    start = max(now, _aware(monday, time(0)))
    try:
        with transaction.atomic():
            ticket = Ticket.objects.create(
                description=task.description, category=task.category, subcategory=task.subcategory,
                urgency=task.urgency, all_machines=task.all_machines, requester=task.created_by,
                responsible=task.responsible, recurring_task=task, week_start=monday, sla_start=start,
                resolution_due_at=end_of_business_week(monday))
            ticket.machines.set(task.machines.all())
            Event.objects.create(ticket=ticket, author=None,
                                 text=f"Tarefa semanal gerada para a semana de {monday:%d/%m/%Y}.")
            notify_ticket(ticket, None, "Nova ocorrência de tarefa semanal.", internal=True)
    except IntegrityError:
        return None
    return ticket


def generate(now=None):
    now = now or timezone.now()
    monday = monday_of(timezone.localdate(now))
    created = missed = 0
    for task in RecurringTask.objects.filter(active=True).prefetch_related("machines"):
        missed += _close_missed(task, monday, now)
        if not Ticket.objects.filter(recurring_task=task, week_start=monday).exists():
            if create_occurrence(task, monday, now):
                created += 1
    return {"created": created, "missed": missed}


def create_from_ticket(ticket, actor):
    """Converte o ticket recém-aberto na 1ª ocorrência de uma nova tarefa semanal."""
    task = RecurringTask.objects.create(
        description=ticket.description, category=ticket.category, subcategory=ticket.subcategory,
        urgency=ticket.urgency, all_machines=ticket.all_machines, responsible=ticket.responsible,
        created_by=actor)
    task.machines.set(ticket.machines.all())
    monday = monday_of(timezone.localdate())
    Ticket.objects.filter(pk=ticket.pk).update(recurring_task=task, week_start=monday)
    ticket.recurring_task, ticket.week_start = task, monday
    return task
