from django.core.management.base import BaseCommand
from tickets.automation import run


class Command(BaseCommand):
    help = "Gera as tarefas semanais e verifica violações/avisos de SLA. Seguro para rodar várias vezes."

    def handle(self, *args, **options):
        result = run()
        t, s = result["tarefas"], result["sla"]
        self.stdout.write(self.style.SUCCESS(
            f"Tarefas criadas: {t['created']} · não realizadas fechadas: {t['missed']} · "
            f"violações: {s['breaches']} · avisos de risco: {s['warnings']}"))
