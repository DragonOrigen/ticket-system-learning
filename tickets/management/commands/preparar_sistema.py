from django.core.management.base import BaseCommand
from django.contrib.auth.models import Group
from tickets.models import Machine
from tickets.sla import ensure_default_policies


class Command(BaseCommand):
    help = "Cria o grupo Tecnicos, o catálogo inicial e as políticas de SLA sugeridas, sem criar usuários ou senhas."

    def handle(self, *args, **options):
        Group.objects.get_or_create(name="Tecnicos")
        names = [f"Máquina {i:02}" for i in range(1, 25)]
        names += [f"ingles-{i}" for i in range(1, 6)] + ["ingles-prof", "Máquina do Educador"]
        for name in names:
            Machine.objects.get_or_create(name=name)
        ensure_default_policies()
        self.stdout.write(self.style.SUCCESS("Grupo, máquinas e políticas de SLA preparados."))
