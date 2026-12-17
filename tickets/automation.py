"""Rotinas automáticas sem servidor extra.

A cada requisição de usuário logado, no máximo uma vez a cada SLA_PROCESS_INTERVAL segundos,
o sistema gera as tarefas semanais e verifica os SLAs. Assim funciona mesmo sem agendador.
O comando `python manage.py processar_sla` faz o mesmo, para quem quiser agendar.
"""
import logging
from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from . import recurring, sla

logger = logging.getLogger(__name__)
LOCK_KEY = "tickets-automation-last-run"


def run(now=None):
    now = now or timezone.now()
    return {"tarefas": recurring.generate(now), "sla": sla.process(now)}


def maybe_run():
    interval = getattr(settings, "SLA_PROCESS_INTERVAL", 300)
    if not cache.add(LOCK_KEY, True, timeout=interval):
        return None
    try:
        return run()
    except Exception:  # nunca derruba a página por causa da rotina
        logger.exception("Falha ao processar SLA e tarefas semanais")
        return None


class AutomationMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(settings, "SLA_AUTO_PROCESS", True) and request.user.is_authenticated:
            maybe_run()
        return self.get_response(request)
