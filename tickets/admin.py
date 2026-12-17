from django.contrib import admin
from .models import Machine, SLAPolicy, Holiday, RecurringTask

# Usuários e grupos são gerenciados pelo admin nativo do Django.
# Tickets e mensagens só são alterados pelo fluxo que registra autoria e histórico.
@admin.register(Machine)
class MachineAdmin(admin.ModelAdmin):
    list_display = ("name", "active")
    search_fields = ("name",)


@admin.register(SLAPolicy)
class SLAPolicyAdmin(admin.ModelAdmin):
    list_display = ("priority", "response_minutes", "resolution_minutes")
    # Alterar uma meta vale para tickets novos e para os que mudarem de prioridade/status depois.


@admin.register(Holiday)
class HolidayAdmin(admin.ModelAdmin):
    list_display = ("date", "name")
    date_hierarchy = "date"


@admin.register(RecurringTask)
class RecurringTaskAdmin(admin.ModelAdmin):
    list_display = ("description", "category", "urgency", "responsible", "active")
    list_filter = ("active", "category")
    filter_horizontal = ("machines",)
    readonly_fields = ("created_by", "created_at")
