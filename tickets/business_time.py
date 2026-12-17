"""Cálculo de horas úteis (expediente configurável + feriados cadastrados no admin)."""
from datetime import datetime, time, timedelta
from django.conf import settings
from django.utils import timezone

MAX_DAYS = 3660  # proteção contra laço infinito se o expediente estiver mal configurado


def _config():
    days = tuple(getattr(settings, "SLA_BUSINESS_DAYS", (0, 1, 2, 3, 4, 5)))
    start = getattr(settings, "SLA_DAY_START", time(8))
    end = getattr(settings, "SLA_DAY_END", time(21))
    return days, start, end


def load_holidays(first, last):
    from .models import Holiday
    return set(Holiday.objects.filter(date__range=(first, last)).values_list("date", flat=True))


def _aware(day, at):
    return timezone.make_aware(datetime.combine(day, at), timezone.get_current_timezone())


def window(day, holidays):
    """Início e fim do expediente no dia, ou None se não houver expediente."""
    days, start, end = _config()
    if day.weekday() not in days or day in holidays or start >= end:
        return None
    return _aware(day, start), _aware(day, end)


def add_business_minutes(start, minutes, holidays=None):
    """Momento em que `minutes` minutos úteis terão passado a partir de `start`."""
    local = timezone.localtime(start)
    day = local.date()
    if holidays is None:
        holidays = load_holidays(day, day + timedelta(days=400))
    remaining = timedelta(minutes=minutes)
    cursor = local
    for _ in range(MAX_DAYS):
        bounds = window(day, holidays)
        if bounds:
            begin, end = bounds
            current = max(begin, cursor)
            if current < end:
                available = end - current
                if remaining <= available:
                    return current + remaining
                remaining -= available
        day += timedelta(days=1)
        cursor = _aware(day, time(0))
    raise ValueError("Expediente sem dias úteis configurados.")


def business_minutes_between(start, end, holidays=None):
    """Minutos úteis entre dois instantes (0 se end <= start)."""
    if not start or not end or end <= start:
        return 0
    first, last = timezone.localtime(start).date(), timezone.localtime(end).date()
    if (last - first).days > MAX_DAYS:
        raise ValueError("Intervalo grande demais.")
    if holidays is None:
        holidays = load_holidays(first, last)
    total = timedelta()
    day = first
    while day <= last:
        bounds = window(day, holidays)
        if bounds:
            begin, finish = max(bounds[0], start), min(bounds[1], end)
            if finish > begin:
                total += finish - begin
        day += timedelta(days=1)
    return int(total.total_seconds() // 60)


def end_of_business_day(day):
    _, _, end = _config()
    return _aware(day, end)


def end_of_business_week(monday):
    """Fim do expediente do último dia útil da semana (sábado, no expediente padrão)."""
    days, _, _ = _config()
    return end_of_business_day(monday + timedelta(days=max(days) if days else 6))


def end_of_day(day):
    return _aware(day, time(23, 59, 59))
