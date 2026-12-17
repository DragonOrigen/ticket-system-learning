"""Notificações internas para os participantes; nenhuma mensagem externa (sem servidor de e-mail)."""
from .models import Notification
from .permissions import technicians


def _send(ticket, recipients, text):
    Notification.objects.bulk_create([
        Notification(recipient_id=pk, ticket=ticket, text=text[:255]) for pk in recipients
    ])


def _team(ticket):
    if ticket.responsible_id:
        return {ticket.responsible_id}
    return set(technicians().values_list("pk", flat=True))


def notify_ticket(ticket, actor, text, internal=False):
    """Solicitante + responsável (ou todos os técnicos, sem responsável). Nota interna não vai ao solicitante."""
    recipients = _team(ticket)
    if not internal:
        recipients.add(ticket.requester_id)
    if actor is not None:
        recipients.discard(actor.pk)
    _send(ticket, recipients, text)


def notify_technicians(ticket, text):
    """Avisos automáticos de SLA: só para a equipe."""
    _send(ticket, _team(ticket), text)
