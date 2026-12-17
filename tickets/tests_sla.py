from datetime import date, datetime, timedelta
from io import StringIO
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from .business_time import add_business_minutes, business_minutes_between
from .models import Ticket, Holiday, Notification, RecurringTask, Message, StatusChange
from . import sla, recurring, automation


def local(*args):
    return timezone.make_aware(datetime(*args), timezone.get_current_timezone())


MONDAY = local(2026, 12, 14, 10, 0)  # segunda-feira, 10h


class BusinessTimeTests(TestCase):
    # Expediente: segunda a sábado, 8h–21h (config/settings.py)
    def test_skips_night_sunday_and_holiday(self):
        self.assertEqual(add_business_minutes(local(2026, 12, 14, 20, 0), 120), local(2026, 12, 15, 9, 0))
        self.assertEqual(add_business_minutes(local(2026, 12, 18, 20, 0), 120), local(2026, 12, 19, 9, 0))  # sex → sáb
        self.assertEqual(add_business_minutes(local(2026, 12, 19, 20, 0), 120), local(2026, 12, 21, 9, 0))  # sáb → seg
        self.assertEqual(add_business_minutes(local(2026, 12, 20, 12, 0), 30), local(2026, 12, 21, 8, 30))  # domingo
        Holiday.objects.create(date=date(2026, 12, 25), name="Natal")
        self.assertEqual(add_business_minutes(local(2026, 12, 24, 20, 0), 120), local(2026, 12, 26, 9, 0))

    def test_minutes_between(self):
        self.assertEqual(business_minutes_between(local(2026, 12, 19, 20, 0), local(2026, 12, 21, 9, 0)), 120)
        self.assertEqual(business_minutes_between(local(2026, 12, 14, 19, 0), local(2026, 12, 14, 23, 0)), 120)
        self.assertEqual(business_minutes_between(local(2026, 12, 14, 21, 30), local(2026, 12, 14, 23, 0)), 0)
        self.assertEqual(business_minutes_between(local(2026, 12, 15), local(2026, 12, 14)), 0)


class SLAFlowTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user("owner")
        self.tech = User.objects.create_user("tech")
        self.tech.groups.add(Group.objects.create(name="Tecnicos"))
        sla.ensure_default_policies()

    def create(self, urgency="alta", category="suporte", when=MONDAY):
        self.client.force_login(self.owner)
        with patch("django.utils.timezone.now", return_value=when):
            self.client.post("/tickets/novo/", {"description": "Falha", "category": category,
                                                 "urgency": urgency, "mode": "nenhuma"})
        return Ticket.objects.latest("pk")

    def attend(self, ticket, when, **data):
        self.client.force_login(self.tech)
        ticket.refresh_from_db()
        payload = {"action": "attendance", "version": ticket.version, "status": ticket.status,
                   "urgency": ticket.urgency, "responsible": self.tech.pk}
        payload.update(data)
        with patch("django.utils.timezone.now", return_value=when):
            response = self.client.post(f"/tickets/{ticket.pk}/", payload)
        self.assertEqual(response.status_code, 302)
        ticket.refresh_from_db()
        return ticket

    def test_deadlines_from_priority(self):
        ticket = self.create("alta")  # 4 h / 13 h úteis (1 dia)
        self.assertEqual(ticket.response_due_at, local(2026, 12, 14, 14, 0))
        self.assertEqual(ticket.resolution_due_at, local(2026, 12, 15, 10, 0))
        critical = self.create("critica")
        self.assertEqual(critical.response_due_at, local(2026, 12, 14, 11, 0))
        task = self.create("alta", category="manutencao")
        self.assertIsNone(task.response_due_at)
        self.assertIsNone(task.resolution_due_at)
        self.assertEqual(task.sla_state, "sem")

    def test_priority_change_recalculates(self):
        ticket = self.attend(self.create("baixa"), MONDAY + timedelta(minutes=5), urgency="critica")
        self.assertEqual(ticket.resolution_due_at, local(2026, 12, 14, 14, 0))
        self.assertIn("prazos de SLA recalculados", ticket.events.last().text)

    def test_public_reply_is_first_response_internal_is_not(self):
        ticket = self.create()
        self.client.force_login(self.tech)
        with patch("django.utils.timezone.now", return_value=MONDAY + timedelta(minutes=10)):
            self.client.post(f"/tickets/{ticket.pk}/", {"action": "message", "text": "Interno", "internal": "on"})
        ticket.refresh_from_db()
        self.assertIsNone(ticket.first_response_at)
        self.assertFalse(Notification.objects.filter(recipient=self.owner).exists())
        with patch("django.utils.timezone.now", return_value=MONDAY + timedelta(minutes=20)):
            self.client.post(f"/tickets/{ticket.pk}/", {"action": "message", "text": "Olá, estou vendo"})
        ticket.refresh_from_db()
        self.assertEqual(ticket.first_response_at, MONDAY + timedelta(minutes=20))
        self.assertFalse(ticket.response_breached)
        self.client.force_login(self.owner)
        page = self.client.get(f"/tickets/{ticket.pk}/")
        self.assertNotContains(page, "Interno")
        self.assertContains(page, "Olá, estou vendo")
        self.assertNotIn("internal", page.context["note"].fields)

    def test_waiting_pauses_and_requester_reply_resumes(self):
        ticket = self.create("alta")
        original = ticket.resolution_due_at
        ticket = self.attend(ticket, MONDAY + timedelta(hours=1), status="aguardando")
        self.assertEqual(ticket.first_response_at, MONDAY + timedelta(hours=1))
        self.assertEqual(ticket.sla_state, "pausado")
        self.client.force_login(self.owner)
        with patch("django.utils.timezone.now", return_value=MONDAY + timedelta(hours=4)):
            self.client.post(f"/tickets/{ticket.pk}/", {"action": "message", "text": "Segue a informação"})
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "andamento")
        self.assertEqual(ticket.sla_paused_minutes, 180)
        self.assertIsNone(ticket.sla_paused_since)
        self.assertEqual(ticket.resolution_due_at, original + timedelta(hours=3))
        self.assertEqual(list(StatusChange.objects.values_list("to_status", flat=True)), ["aguardando", "andamento"])

    def test_breach_and_warning_notify_once(self):
        ticket = self.create("critica")  # resposta 11h, resolução 14h
        Ticket.objects.filter(pk=ticket.pk).update(responsible=self.tech)
        self.assertEqual(sla.process(local(2026, 12, 14, 10, 50))["warnings"], 1)
        self.assertEqual(sla.process(local(2026, 12, 14, 10, 55))["warnings"], 0)
        result = sla.process(local(2026, 12, 14, 11, 30))
        self.assertEqual(result["breaches"], 1)
        self.assertEqual(sla.process(local(2026, 12, 14, 11, 40))["breaches"], 0)
        ticket.refresh_from_db()
        self.assertTrue(ticket.response_breached)
        texts = list(Notification.objects.filter(recipient=self.tech).values_list("text", flat=True))
        self.assertIn("SLA de primeira resposta violado.", texts)
        self.assertTrue(any(text.startswith("SLA em risco") for text in texts))
        self.assertFalse(Notification.objects.filter(recipient=self.owner, text__startswith="SLA").exists())

    def test_resolve_on_time_and_late(self):
        on_time = self.attend(self.create("alta"), MONDAY + timedelta(hours=2), status="resolvido")
        self.assertEqual(on_time.sla_state, "cumprido")
        late = self.attend(self.create("alta"), local(2026, 12, 16, 10, 0), status="resolvido")
        self.assertTrue(late.resolution_breached)
        self.assertEqual(late.sla_state, "violado")

    def test_requester_cannot_change_priority_or_edit_closed_but_can_reopen(self):
        ticket = self.create("baixa")
        self.client.force_login(self.owner)
        self.client.post(f"/tickets/{ticket.pk}/editar/", {"description": "Novo texto", "category": "suporte",
            "urgency": "critica", "mode": "nenhuma", "version": ticket.version})
        ticket.refresh_from_db()
        self.assertEqual(ticket.description, "Novo texto")
        self.assertEqual(ticket.urgency, "baixa")
        ticket = self.attend(ticket, MONDAY + timedelta(hours=1), status="resolvido")
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.get(f"/tickets/{ticket.pk}/editar/"), f"/tickets/{ticket.pk}/")
        self.client.post(f"/tickets/{ticket.pk}/", {"action": "reopen"})
        ticket.refresh_from_db()
        self.assertEqual(ticket.status, "andamento")
        self.assertEqual(ticket.reopen_count, 1)
        self.assertIsNone(ticket.completed_at)
        Ticket.objects.filter(pk=ticket.pk).update(status="fechado")
        self.assertEqual(self.client.post(f"/tickets/{ticket.pk}/", {"action": "reopen"}).status_code, 403)

    def test_reports_show_sla_compliance(self):
        self.attend(self.create("alta"), MONDAY + timedelta(hours=2), status="resolvido")
        self.attend(self.create("alta"), local(2026, 12, 16, 10, 0), status="resolvido")
        self.client.force_login(self.tech)
        response = self.client.get("/relatorios/")
        self.assertEqual(response.context["resolution_percent"], 50.0)
        self.assertEqual(response.context["resolution_sample"], 2)
        self.assertEqual(response.context["response_percent"], 50.0)
        self.assertContains(response, "Resolução no prazo")

    def test_pages_render_with_sla(self):
        self.create("critica")
        self.client.force_login(self.tech)
        for path in ("/", "/suporte/", "/dashboard/", "/relatorios/", "/tarefas-semanais/", "/ajuda/"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertContains(self.client.get("/", {"sort": "sla"}), "SLA")


class WeeklyTaskTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user("owner")
        self.tech = User.objects.create_user("tech")
        self.tech.groups.add(Group.objects.create(name="Tecnicos"))

    def create_weekly(self, when=MONDAY, category="manutencao"):
        self.client.force_login(self.tech)
        with patch("django.utils.timezone.now", return_value=when):
            return self.client.post("/tickets/novo/", {"description": "Limpar laboratório", "category": category,
                "urgency": "media", "mode": "nenhuma", "repeat_weekly": "on"})

    def test_only_technicians_and_only_tasks(self):
        from .forms import TicketForm
        self.assertNotIn("repeat_weekly", TicketForm().fields)
        self.assertIn("repeat_weekly", TicketForm(technician=True).fields)
        response = self.create_weekly(category="suporte")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(RecurringTask.objects.exists())
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get("/tarefas-semanais/").status_code, 403)

    def test_weekly_reset_every_monday(self):
        self.assertEqual(self.create_weekly(when=local(2026, 12, 16, 9, 0)).status_code, 302)  # quarta
        task = RecurringTask.objects.get()
        first = Ticket.objects.get()
        self.assertEqual(first.week_start, date(2026, 12, 14))
        self.assertEqual(first.resolution_due_at, local(2026, 12, 19, 21, 0))  # sábado 21h
        # mesma semana: nada novo
        self.assertEqual(recurring.generate(local(2026, 12, 17, 9, 0))["created"], 0)
        # segunda seguinte: fecha a antiga como não realizada e cria a nova
        result = recurring.generate(local(2026, 12, 21, 7, 0))
        self.assertEqual(result, {"created": 1, "missed": 1})
        first.refresh_from_db()
        self.assertEqual(first.status, "fechado")
        self.assertTrue(first.missed)
        self.assertEqual(first.sla_state, "violado")
        second = Ticket.objects.exclude(pk=first.pk).get()
        self.assertEqual((second.week_start, second.status, second.recurring_task), (date(2026, 12, 21), "novo", task))
        self.assertEqual(second.resolution_due_at, local(2026, 12, 26, 21, 0))
        self.assertEqual(recurring.generate(local(2026, 12, 21, 8, 0)), {"created": 0, "missed": 0})
        # concluída na semana: não é marcada como não realizada
        Ticket.objects.filter(pk=second.pk).update(status="resolvido", completed_at=local(2026, 12, 22, 9, 0))
        self.assertEqual(recurring.generate(local(2026, 12, 28, 8, 0)), {"created": 1, "missed": 0})
        # pausada: não gera mais
        self.client.post("/tarefas-semanais/", {"task_id": task.pk, "active": "0"})
        self.assertEqual(recurring.generate(local(2027, 1, 4, 8, 0))["created"], 0)
        page = self.client.get("/tarefas-semanais/")
        self.assertContains(page, "Reativar")

    @override_settings(SLA_AUTO_PROCESS=True)
    def test_runs_automatically_and_by_command(self):
        self.create_weekly(when=local(2026, 12, 16, 9, 0))
        cache.clear()
        with patch("django.utils.timezone.now", return_value=local(2026, 12, 21, 9, 0)):
            self.client.force_login(self.tech)  # sessão de 8 h: login no horário simulado
            self.client.get("/ajuda/")
        self.assertEqual(Ticket.objects.count(), 2)
        with patch("django.utils.timezone.now", return_value=local(2026, 12, 28, 9, 0)):
            self.client.force_login(self.tech)
            self.client.get("/ajuda/")  # dentro do intervalo: não roda de novo
            self.assertEqual(Ticket.objects.count(), 2)
            call_command("processar_sla", stdout=StringIO())
        self.assertEqual(Ticket.objects.count(), 3)
        cache.clear()
        self.assertIsNotNone(automation.maybe_run())
        self.assertIsNone(automation.maybe_run())
