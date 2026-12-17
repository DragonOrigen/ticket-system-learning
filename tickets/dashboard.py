"""Indicadores operacionais simples. Limites em dias, sem pontuação opaca."""
from datetime import timedelta
from django.utils import timezone

from .models import SUPPORT_CATEGORIES, CLOSED_STATUSES  # noqa: F401 (reexportado)
OLD_DAYS = 7
STALE_DAYS = 3
PRIORITY = {"critica": 0, "alta": 1, "media": 2, "baixa": 3}


def build_dashboard(tickets, technician):
    records = list(tickets)
    opened = [t for t in records if t.status not in CLOSED_STATUSES]
    result = {"total": len(records), "opened": len(opened),
              "closed": len(records) - len(opened),
              "waiting": sum(t.status == "aguardando" for t in opened)}
    states = [t.sla_state for t in opened]
    result.update(sla_breached=states.count("violado"), sla_risk=states.count("risco"),
                  sla_paused=states.count("pausado"), sla_ok=states.count("ok"))
    # Mantém três colunas, sem esconder estados intermediários.
    groups = [
        ("Novo", ("novo",)),
        ("Em andamento", ("andamento", "aguardando")),
        ("Resolvido", CLOSED_STATUSES),
    ]
    result["kanban_columns"] = [
        {"title": title, "tickets": [ticket for ticket in records if ticket.status in statuses]}
        for title, statuses in groups
    ]
    if not technician:
        return result
    now = timezone.now()
    alerts = []
    for ticket in opened:
        reasons = []
        state = ticket.sla_state
        if state == "violado":
            reasons.append("SLA violado")
        elif state == "risco":
            reasons.append("SLA em risco")
        elif ticket.overdue:
            reasons.append("Prazo de atendimento vencido")
        if (now - ticket.created_at).days >= OLD_DAYS:
            reasons.append(f"Aberto há pelo menos {OLD_DAYS} dias")
        if (now - ticket.updated_at).days >= STALE_DAYS:
            reasons.append(f"Sem atualização há pelo menos {STALE_DAYS} dias")
        if ticket.urgency == "critica" and not ticket.responsible_id:
            reasons.append("Crítico sem responsável")
        if reasons:
            alerts.append({"ticket": ticket, "reasons": reasons})
    result["alerts"] = alerts
    far = now + timedelta(days=36500)
    # Violados primeiro; depois quem vence antes; empate: prioridade, sem responsável, mais antigo.
    result["priority"] = sorted(opened, key=lambda t: (
        t.sla_state != "violado", t.next_deadline or far, PRIORITY[t.urgency],
        t.responsible_id is not None, t.created_at))[:10]
    return result
