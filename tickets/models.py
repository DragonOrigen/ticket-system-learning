from django.conf import settings
from django.db import models
from django.utils import timezone

# Fonte única dos grupos de status/categorias usados em todo o sistema.
SUPPORT_CATEGORIES = ("hardware", "suporte", "falha_software")
CLOSED_STATUSES = ("resolvido", "fechado")
PAUSED_STATUSES = ("aguardando",)
PRIORITY_ORDER = ("critica", "alta", "media", "baixa")


class Machine(models.Model):
    name = models.CharField("nome", max_length=100, unique=True)
    active = models.BooleanField("ativa", default=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "máquina"

    def __str__(self):
        return self.name


class Ticket(models.Model):
    class Category(models.TextChoices):
        HARDWARE = "hardware", "Hardware"
        SUPPORT = "suporte", "Suporte geral"
        SOFTWARE_ISSUE = "falha_software", "Problema de software"
        SOFTWARE = "software", "Instalação de software"
        MAINTENANCE = "manutencao", "Manutenção preventiva"
        OTHER = "outros", "Outros serviços"

    class Subcategory(models.TextChoices):
        PRACTICAL_CLASS = "aula_pratica", "Aula prática"
        HUB = "hub", "Hub"
        PERIODIC_MAINTENANCE = "manutencao_periodica", "Manutenção periódica"
        HEADPHONES = "fones", "Fones"
        KEYBOARDS = "teclados", "Teclados"
        EQUIPMENT = "equipamentos", "Equipamentos"
        PC_SUPPORT = "suporte_pc", "Suporte PC"
        MOV_EDU = "ticket_mov_edu", "Ticket Mov Edu"
        BRIGHT_MINDS = "mentes_brilhantes", "Mentes brilhantes"
        ROOM_ORGANIZATION = "organizacao_sala", "Organização da sala"

    subcategory = models.CharField("subcategoria", max_length=30,
                                   choices=Subcategory.choices, blank=True, default="")
    category = models.CharField("categoria", max_length=20, choices=Category.choices, default=Category.SUPPORT)

    class Status(models.TextChoices):
        NEW = "novo", "Novo"
        WORKING = "andamento", "Em Andamento"
        WAITING = "aguardando", "Aguardando Resposta"
        RESOLVED = "resolvido", "Resolvido"
        CLOSED = "fechado", "Fechado"

    class Urgency(models.TextChoices):
        LOW = "baixa", "Baixa"
        MEDIUM = "media", "Média"
        HIGH = "alta", "Alta"
        CRITICAL = "critica", "Crítica"

    description = models.TextField("descrição", max_length=10000)
    requester = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="requests")
    responsible = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="assignments", null=True, blank=True)
    # O campo continua se chamando "urgency" por compatibilidade; na tela é a prioridade do SLA.
    urgency = models.CharField("prioridade", max_length=10, choices=Urgency.choices, default=Urgency.MEDIUM)
    status = models.CharField("status", max_length=12, choices=Status.choices, default=Status.NEW)
    all_machines = models.BooleanField(default=False)
    machines = models.ManyToManyField(Machine, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    version = models.PositiveIntegerField(default=1)
    due_date = models.DateField("prazo combinado", null=True, blank=True,
                                help_text="Opcional. Substitui o prazo de resolução calculado pelo SLA.")
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="trashed_tickets")

    # --- SLA ---
    sla_start = models.DateTimeField(null=True, blank=True)
    response_due_at = models.DateTimeField(null=True, blank=True)
    resolution_due_at = models.DateTimeField(null=True, blank=True)
    first_response_at = models.DateTimeField(null=True, blank=True)
    sla_paused_since = models.DateTimeField(null=True, blank=True)
    sla_paused_minutes = models.PositiveIntegerField(default=0)
    response_breached = models.BooleanField(default=False)
    resolution_breached = models.BooleanField(default=False)
    sla_warned = models.BooleanField(default=False)
    reopen_count = models.PositiveIntegerField(default=0)

    # --- Tarefa semanal ---
    recurring_task = models.ForeignKey("RecurringTask", null=True, blank=True, on_delete=models.SET_NULL,
                                       related_name="occurrences")
    week_start = models.DateField(null=True, blank=True)
    missed = models.BooleanField(default=False)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["recurring_task", "week_start"],
                                               name="unique_weekly_occurrence_v2")]

    @property
    def code(self):
        return f"TKT-{self.pk:03d}"

    def __str__(self):
        return self.code

    @property
    def is_open(self):
        return self.status not in CLOSED_STATUSES

    @property
    def is_support(self):
        return self.category in SUPPORT_CATEGORIES

    @property
    def sla_state(self):
        """Estado do SLA para exibição: sem, cumprido, violado, pausado, risco ou ok."""
        if not self.response_due_at and not self.resolution_due_at:
            return "sem"
        now = timezone.now()
        if not self.is_open:
            return "violado" if (self.response_breached or self.resolution_breached) else "cumprido"
        if self.response_breached or self.resolution_breached:
            return "violado"
        if self.response_due_at and not self.first_response_at and now > self.response_due_at:
            return "violado"
        if self.status in PAUSED_STATUSES and self.sla_paused_since:
            return "pausado"
        if self.resolution_due_at and now > self.resolution_due_at:
            return "violado"
        deadline = self.next_deadline
        if self.sla_warned or (deadline and self.sla_start and deadline > self.sla_start and
                               (deadline - now) <= (deadline - self.sla_start) * 0.25):
            return "risco"
        return "ok"

    @property
    def next_deadline(self):
        if self.response_due_at and not self.first_response_at:
            return self.response_due_at
        return self.resolution_due_at

    @property
    def sla_label(self):
        return {"sem": "Sem SLA", "cumprido": "SLA cumprido", "violado": "SLA violado",
                "pausado": "SLA pausado", "risco": "SLA em risco", "ok": "No prazo"}[self.sla_state]

    @property
    def overdue(self):
        if self.deleted_at or not self.is_open:
            return False
        if self.due_date:  # prazo combinado manda sobre o SLA calculado
            return self.due_date < timezone.localdate()
        return self.sla_state == "violado"


class Message(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="messages")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    text = models.TextField(max_length=10000)
    internal = models.BooleanField("nota interna", default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]


class Event(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="events")
    # Sem autor = ação automática do sistema (SLA, tarefas semanais).
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]


class StatusChange(models.Model):
    """Histórico estruturado: permite medir tempo por status e pausas."""
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="status_changes")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    from_status = models.CharField(max_length=12)
    to_status = models.CharField(max_length=12)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["created_at", "pk"]


class SLAPolicy(models.Model):
    priority = models.CharField("prioridade", max_length=10, choices=Ticket.Urgency.choices, unique=True)
    response_minutes = models.PositiveIntegerField("primeira resposta (minutos úteis)")
    resolution_minutes = models.PositiveIntegerField("resolução (minutos úteis)")

    class Meta:
        verbose_name = "política de SLA"
        verbose_name_plural = "políticas de SLA"

    def __str__(self):
        return f"{self.get_priority_display()}: resposta {self.response_minutes} min, resolução {self.resolution_minutes} min"


class Holiday(models.Model):
    date = models.DateField("data", unique=True)
    name = models.CharField("nome", max_length=100)

    class Meta:
        ordering = ["date"]
        verbose_name = "feriado"

    def __str__(self):
        return f"{self.date:%d/%m/%Y} — {self.name}"


class RecurringTask(models.Model):
    """Modelo de tarefa que gera um ticket novo toda segunda-feira."""
    description = models.TextField("descrição", max_length=10000)
    category = models.CharField("categoria", max_length=20, choices=Ticket.Category.choices)
    subcategory = models.CharField("subcategoria", max_length=30, choices=Ticket.Subcategory.choices,
                                   blank=True, default="")
    urgency = models.CharField("prioridade", max_length=10, choices=Ticket.Urgency.choices,
                               default=Ticket.Urgency.MEDIUM)
    all_machines = models.BooleanField(default=False)
    machines = models.ManyToManyField(Machine, blank=True)
    responsible = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="recurring_assignments", verbose_name="responsável")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   related_name="recurring_created")
    active = models.BooleanField("ativa", default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["description"]
        verbose_name = "tarefa semanal"
        verbose_name_plural = "tarefas semanais"

    def __str__(self):
        return self.description[:60]


class SpreadsheetImport(models.Model):
    """Origem estável para não duplicar tickets ao reler a mesma planilha."""
    ticket = models.OneToOneField(Ticket, on_delete=models.PROTECT, related_name="spreadsheet_import")
    source = models.CharField(max_length=100)
    original_id = models.CharField(max_length=100)
    original_requester = models.CharField(max_length=150)
    original_equipment = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    replies = models.TextField(blank=True)
    imported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["source", "original_id"], name="unique_spreadsheet_ticket")]


class Attachment(models.Model):
    """Arquivos pequenos no banco: backup único e sem disco efêmero no deploy."""
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="attachments")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    data = models.BinaryField()
    size = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)


class Notification(models.Model):
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE)
    text = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
