"""Regras de SLA: prazos em horas úteis, pausa, primeira resposta, violações e avisos.

Toda mudança de status, prioridade, categoria ou prazo combinado passa por `after_change`,
que grava o histórico estruturado e recalcula os prazos do ticket.
"""
from datetime import timedelta
from django.db import transaction
from django.utils import timezone
from .business_time import (add_business_minutes, business_minutes_between, end_of_business_week,
                            end_of_day, load_holidays)
from .models import (Ticket, SLAPolicy, StatusChange, Event, SUPPORT_CATEGORIES, CLOSED_STATUSES,
                     PAUSED_STATUSES)
from .notifications import notify_technicians

WARNING_SHARE = 0.25  # avisa quando resta 25% do prazo
SLA_FIELDS = ["sla_start", "response_due_at", "resolution_due_at", "first_response_at", "sla_paused_since",
              "sla_paused_minutes", "response_breached", "resolution_breached", "sla_warned", "reopen_count"]

# Metas sugeridas (minutos úteis; 1 dia útil = 13 h no expediente seg–sáb, 8h–21h).
DAY = 13 * 60
DEFAULT_POLICIES = {
    "critica": (60, 240),            # 1 h / 4 h
    "alta": (240, DAY),              # 4 h / 1 dia útil
    "media": (DAY, 3 * DAY),         # 1 dia / 3 dias úteis
    "baixa": (2 * DAY, 5 * DAY),     # 2 dias / 5 dias úteis
}


def ensure_default_policies():
    for priority, (response, resolution) in DEFAULT_POLICIES.items():
        SLAPolicy.objects.get_or_create(priority=priority, defaults={
            "response_minutes": response, "resolution_minutes": resolution})


def compute_deadlines(ticket):
    """(prazo de primeira resposta, prazo de resolução) para o estado atual do ticket."""
    start = ticket.sla_start or ticket.created_at or timezone.now()
    manual = end_of_day(ticket.due_date) if ticket.due_date else None
    if ticket.recurring_task_id and ticket.week_start:
        return None, manual or end_of_business_week(ticket.week_start)
    if ticket.category not in SUPPORT_CATEGORIES:
        return None, manual
    policy = SLAPolicy.objects.filter(priority=ticket.urgency).first()
    if not policy:
        return None, manual
    response = add_business_minutes(start, policy.response_minutes)
    resolution = manual or add_business_minutes(start, policy.resolution_minutes + ticket.sla_paused_minutes)
    return response, resolution


def breach_flags(ticket, now):
    response = bool(ticket.response_due_at and (ticket.first_response_at or now) > ticket.response_due_at)
    if ticket.status in CLOSED_STATUSES:
        end = ticket.completed_at or now
    elif ticket.sla_paused_since:
        end = ticket.sla_paused_since
    else:
        end = now
    resolution = bool(ticket.resolution_due_at and end > ticket.resolution_due_at)
    return response, resolution


def _refresh(ticket, now):
    deadlines = compute_deadlines(ticket)
    if deadlines != (ticket.response_due_at, ticket.resolution_due_at):
        ticket.response_due_at, ticket.resolution_due_at = deadlines
        ticket.sla_warned = False
    ticket.response_breached, ticket.resolution_breached = breach_flags(ticket, now)
    ticket.save(update_fields=SLA_FIELDS)


def initialize(ticket, now=None):
    """Chamado logo após criar o ticket."""
    now = now or timezone.now()
    ticket.sla_start = ticket.sla_start or ticket.created_at or now
    _refresh(ticket, now)


def snapshot(ticket):
    return {"status": ticket.status, "urgency": ticket.urgency, "category": ticket.category,
            "due_date": ticket.due_date}


def after_change(pk, before, actor, technician, now=None):
    """Aplica as regras depois que status/prioridade/categoria/prazo mudaram no banco."""
    now = now or timezone.now()
    with transaction.atomic():
        ticket = Ticket.objects.select_for_update().get(pk=pk)
        ticket.sla_start = ticket.sla_start or ticket.created_at
        old_status = before["status"]
        if old_status != ticket.status:
            StatusChange.objects.create(ticket=ticket, author=actor, from_status=old_status,
                                        to_status=ticket.status, created_at=now)
            if old_status in PAUSED_STATUSES and ticket.sla_paused_since:
                ticket.sla_paused_minutes += business_minutes_between(ticket.sla_paused_since, now)
                ticket.sla_paused_since = None
            if ticket.status in PAUSED_STATUSES and not ticket.sla_paused_since:
                ticket.sla_paused_since = now
            if technician and not ticket.first_response_at:
                ticket.first_response_at = now
            if old_status in CLOSED_STATUSES and ticket.status not in CLOSED_STATUSES:
                ticket.reopen_count += 1
        _refresh(ticket, now)
    return ticket


def register_message(ticket, actor, technician, internal, now=None):
    """Resposta pública de técnico = primeira resposta. Resposta do solicitante retoma o relógio."""
    now = now or timezone.now()
    if technician and not internal and not ticket.first_response_at:
        with transaction.atomic():
            current = Ticket.objects.select_for_update().get(pk=ticket.pk)
            if not current.first_response_at:
                current.first_response_at = now
                _refresh(current, now)
    elif not technician and ticket.status in PAUSED_STATUSES:
        before = snapshot(ticket)
        changed = Ticket.objects.filter(pk=ticket.pk, status__in=PAUSED_STATUSES).update(status="andamento")
        if changed:
            Event.objects.create(ticket=ticket, author=None,
                                 text="Solicitante respondeu: status voltou para Em Andamento e o SLA foi retomado.")
            after_change(ticket.pk, before, actor, technician=False, now=now)


def _claim(pk, field):
    """Marca o flag só uma vez, mesmo com duas execuções simultâneas."""
    return Ticket.objects.filter(pk=pk, **{field: False}).update(**{field: True}) == 1


def process(now=None):
    """Detecta violações e tickets em risco; avisa os técnicos uma única vez por evento."""
    now = now or timezone.now()
    tickets = list(Ticket.objects.filter(deleted_at__isnull=True).exclude(status__in=CLOSED_STATUSES)
                   .exclude(response_due_at__isnull=True, resolution_due_at__isnull=True))
    if not tickets:
        return {"breaches": 0, "warnings": 0}
    first = min(timezone.localtime(t.sla_start or t.created_at).date() for t in tickets)
    holidays = load_holidays(first - timedelta(days=1), timezone.localdate(now) + timedelta(days=400))
    breaches = warnings = 0
    for ticket in tickets:
        response, resolution = breach_flags(ticket, now)
        if response and not ticket.response_breached and _claim(ticket.pk, "response_breached"):
            breaches += 1
            Event.objects.create(ticket=ticket, author=None, text="SLA de primeira resposta violado.")
            notify_technicians(ticket, "SLA de primeira resposta violado.")
        if resolution and not ticket.resolution_breached and _claim(ticket.pk, "resolution_breached"):
            breaches += 1
            Event.objects.create(ticket=ticket, author=None, text="SLA de resolução violado.")
            notify_technicians(ticket, "SLA de resolução violado.")
        if response or resolution or ticket.sla_warned or ticket.sla_paused_since:
            continue
        deadline = ticket.next_deadline
        if not deadline:
            continue
        start = ticket.sla_start or ticket.created_at
        total = business_minutes_between(start, deadline, holidays)
        if deadline == ticket.resolution_due_at:
            total -= ticket.sla_paused_minutes
        remaining = business_minutes_between(now, deadline, holidays)
        if total > 0 and remaining <= total * WARNING_SHARE and _claim(ticket.pk, "sla_warned"):
            warnings += 1
            local = timezone.localtime(deadline)
            notify_technicians(ticket, f"SLA em risco: vence em {local:%d/%m %H:%M}.")
    return {"breaches": breaches, "warnings": warnings}
