from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q, F
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from .forms import TicketForm, AttendanceForm, MessageForm, EditTicketForm
from .models import Ticket, Message, Event
from .permissions import is_technician, visible_tickets
from .dashboard import SUPPORT_CATEGORIES, build_dashboard
from django.core.paginator import Paginator
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseBadRequest
from .notifications import notify_ticket
from .sorting import sort_tickets, SORT_CHOICES
from .forms import AttachmentForm
from . import sla, recurring
from .models import CLOSED_STATUSES

FIELD_LABELS = {"status": "Status", "urgency": "Prioridade", "responsible_id": "Responsável (ID)",
                "due_date": "Prazo combinado", "category": "Categoria", "subcategory": "Subcategoria",
                "description": "Descrição", "all_machines": "Todas as máquinas"}


@login_required
def ticket_list(request, area=None):
    tickets = visible_tickets(request.user)
    if area == "support":
        tickets = tickets.filter(category__in=SUPPORT_CATEGORIES)
    elif area == "tasks":
        tickets = tickets.exclude(category__in=SUPPORT_CATEGORIES)
    query = request.GET.get("q", "").strip()
    if query:
        search = Q(description__icontains=query) | Q(machines__name__icontains=query)
        number = query.upper().removeprefix("TKT-")
        if number.isdigit():
            search |= Q(pk=int(number))
        tickets = tickets.filter(search).distinct()
    status = request.GET.get("status", "")
    urgency = request.GET.get("urgency", "")
    category = request.GET.get("category", "")
    subcategory = request.GET.get("subcategory", "")
    if subcategory == "none":
        tickets = tickets.filter(subcategory="")
    elif subcategory:
        tickets = tickets.filter(subcategory=subcategory)
    if category:
        tickets = tickets.filter(category=category)
    if status:
        tickets = tickets.filter(status=status)
    if urgency:
        tickets = tickets.filter(urgency=urgency)
    tickets, selected_sort = sort_tickets(tickets, request.GET.get("sort", "newest"))
    return render(request, "tickets/list.html", {
        "sort_choices": SORT_CHOICES, "selected_sort": selected_sort,
        "page": Paginator(tickets, 25).get_page(request.GET.get("page")), "query": query,
        "statuses": Ticket.Status.choices, "urgencies": Ticket.Urgency.choices,
        "area": area, "title": {"support": "Suporte de software / hardware", "tasks": "Tarefas e serviços"}.get(area, "Todos os chamados"),
        "selected_status": status, "selected_urgency": urgency,
        "categories": Ticket.Category.choices, "selected_category": category,
        "subcategories": Ticket.Subcategory.choices, "selected_subcategory": subcategory,
    })


@login_required
def ticket_create(request):
    technician = is_technician(request.user)
    form = TicketForm(request.POST or None, technician=technician,
                      initial={"category": "manutencao" if request.GET.get("area") == "tasks" else "suporte"})
    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            ticket = form.save(commit=False)
            ticket.all_machines = form.cleaned_data["mode"] == "todas"
            ticket.requester = request.user
            ticket.save()
            form.save_m2m()
            weekly = form.cleaned_data.get("repeat_weekly")
            if weekly:
                recurring.create_from_ticket(ticket, request.user)
            sla.initialize(ticket)
            Event.objects.create(ticket=ticket, author=request.user, text="Ticket aberto." + (
                " Tarefa semanal criada: um novo ticket será gerado toda segunda-feira." if weekly else ""))
            notify_ticket(ticket, request.user, "Novo ticket aberto.")
        return redirect("ticket_detail", pk=ticket.pk)
    return render(request, "tickets/form.html", {"form": form})


@login_required
def ticket_detail(request, pk):
    # A checagem se aplica tanto à leitura quanto às mensagens e alterações.
    ticket = get_object_or_404(visible_tickets(request.user), pk=pk)
    technician = is_technician(request.user)
    attendance = AttendanceForm(instance=ticket, initial={"version": ticket.version})
    note = MessageForm(technician=technician)
    attachment_form = AttachmentForm()
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "attachment":
            from .extras import save_attachment
            attachment_form = AttachmentForm(request.POST, request.FILES)
            if attachment_form.is_valid():
                if save_attachment(ticket, request.user, attachment_form.cleaned_data["file"]):
                    return redirect("ticket_detail", pk=pk)
                attachment_form.add_error(None, "Limite de 10 anexos por ticket atingido.")
        elif action == "message":
            note = MessageForm(request.POST, technician=technician)
            if note.is_valid():
                internal = note.cleaned_data.get("internal", False)
                with transaction.atomic():
                    Message.objects.create(ticket=ticket, author=request.user, text=note.cleaned_data["text"],
                                           internal=internal)
                    notify_ticket(ticket, request.user, "Nova nota interna." if internal else "Nova resposta no ticket.",
                                  internal=internal)
                    Ticket.objects.filter(pk=pk).update(updated_at=timezone.now(), version=F("version") + 1)
                    sla.register_message(ticket, request.user, technician, internal)
                return redirect("ticket_detail", pk=pk)
        elif action == "reopen":
            allowed = ("resolvido", "fechado") if technician else ("resolvido",)
            if ticket.status not in allowed:
                raise PermissionDenied
            before = sla.snapshot(ticket)
            with transaction.atomic():
                changed = Ticket.objects.filter(pk=pk, status__in=allowed).update(
                    status="andamento", completed_at=None, updated_at=timezone.now(), version=F("version") + 1)
                if changed:
                    Event.objects.create(ticket=ticket, author=request.user, text="Ticket reaberto.")
                    notify_ticket(ticket, request.user, "Ticket reaberto.")
                    sla.after_change(pk, before, request.user, technician)
            return redirect("ticket_detail", pk=pk)
        elif action == "attendance":
            if not technician:
                raise PermissionDenied
            previous = {field: getattr(ticket, field) for field in ("status", "urgency", "responsible_id", "due_date")}
            before = sla.snapshot(ticket)
            attendance = AttendanceForm(request.POST, instance=ticket)
            if attendance.is_valid():
                data = attendance.cleaned_data
                now = timezone.now()
                completed = (ticket.completed_at or now) if data["status"] in CLOSED_STATUSES else None
                with transaction.atomic():
                    # Comparação e atualização em uma instrução: impede sobrescrever versão antiga.
                    changed = Ticket.objects.filter(pk=pk, version=data["version"]).update(
                        status=data["status"], urgency=data["urgency"], responsible=data["responsible"],
                        completed_at=completed, due_date=data["due_date"], updated_at=now, version=F("version") + 1,
                    )
                    if changed:
                        notify_ticket(ticket, request.user, "Atendimento, responsável ou prazo atualizado.")
                        details = []
                        for field in previous:
                            value = getattr(ticket, field)
                            if previous[field] != value:
                                details.append(f"{FIELD_LABELS[field]}: {previous[field]} → {value}")
                        if previous["urgency"] != ticket.urgency or previous["due_date"] != ticket.due_date:
                            details.append("prazos de SLA recalculados")
                        Event.objects.create(ticket=ticket, author=request.user,
                                             text="; ".join(details) or "Atendimento atualizado.")
                        sla.after_change(pk, before, request.user, technician=True, now=now)
                if changed:
                    messages.success(request, "Atendimento atualizado.")
                    return redirect("ticket_detail", pk=pk)
                attendance.add_error(None, "Outro usuário atualizou o chamado. Recarregue a página antes de salvar.")
        else:
            return HttpResponseBadRequest("Ação inválida.")
    visible_messages = ticket.messages.select_related("author")
    if not technician:
        visible_messages = visible_messages.filter(internal=False)
    can_reopen = ticket.status == "resolvido" or (technician and ticket.status == "fechado")
    return render(request, "tickets/detail.html", {"ticket": ticket, "technician": technician,
                                                    "ticket_messages": visible_messages, "can_reopen": can_reopen,
                                                    "status_changes": ticket.status_changes.select_related("author"),
                                                    "attendance": attendance, "note": note, "attachment_form": attachment_form,
                                                    "attachments": ticket.attachments.defer("data").select_related("author")})


@login_required
def dashboard(request):
    technician = is_technician(request.user)
    area = request.GET.get("area", "all")
    if area not in ("all", "support", "tasks"):
        area = "all"
    tickets = visible_tickets(request.user)
    if area == "support":
        tickets = tickets.filter(category__in=SUPPORT_CATEGORIES)
    elif area == "tasks":
        tickets = tickets.exclude(category__in=SUPPORT_CATEGORIES)
    context = build_dashboard(tickets, technician)
    context["selected_area"] = area
    context["dashboard_filters"] = [("all", "Todos"), ("support", "Suporte"), ("tasks", "Tarefas")]
    context["technician"] = technician
    return render(request, "tickets/dashboard.html", context)


@login_required
def help_page(request):
    return render(request, "tickets/help.html")


@login_required
def ticket_edit(request, pk):
    ticket = get_object_or_404(visible_tickets(request.user), pk=pk)
    technician = is_technician(request.user)
    if not technician and not ticket.is_open:
        messages.error(request, "Tickets concluídos não podem ser editados. Use Reabrir ou envie uma mensagem.")
        return redirect("ticket_detail", pk=pk)
    before = sla.snapshot(ticket)
    count = ticket.machines.count()
    initial = {"version": ticket.version, "mode": "todas" if ticket.all_machines else ("nenhuma" if not count else ("uma" if count == 1 else "varias"))}
    previous = {key: getattr(ticket, key) for key in ("category", "subcategory", "description", "urgency", "all_machines")}
    previous_machines = set(ticket.machines.values_list("pk", flat=True))
    form = EditTicketForm(request.POST or None, instance=ticket, initial=initial, technician=technician)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        data["all_machines"] = data["mode"] == "todas"
        data.setdefault("urgency", previous["urgency"])
        with transaction.atomic():
            changed = Ticket.objects.filter(pk=pk, version=data["version"]).update(
                category=data["category"], subcategory=data["subcategory"], description=data["description"], urgency=data["urgency"],
                all_machines=data["all_machines"],
                updated_at=timezone.now(), version=F("version") + 1)
            if changed:
                changes = [f"{FIELD_LABELS[key]}: {previous[key]} → {data[key]}" for key in previous if previous[key] != data[key]]
                selected = set(data["machines"].values_list("pk", flat=True))
                if selected != previous_machines:
                    changes.append(f"Máquinas (IDs): {sorted(previous_machines)} → {sorted(selected)}")
                ticket.machines.set(data["machines"])
                Event.objects.create(ticket=ticket, author=request.user,
                    text="Edição: " + ("; ".join(changes) or "sem alteração de conteúdo"))
                notify_ticket(ticket, request.user, "Conteúdo do ticket atualizado.")
                if before["urgency"] != data["urgency"] or before["category"] != data["category"]:
                    sla.after_change(pk, before, request.user, technician)
        if changed:
            return redirect("ticket_detail", pk=pk)
        form.add_error(None, "O chamado mudou. Recarregue a página antes de salvar.")
    return render(request, "tickets/edit.html", {"form": form, "ticket": ticket})
