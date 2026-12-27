"""Local visiting hours. A dated row replaces the entire weekly row for that day."""
import calendar
import re
from collections import defaultdict
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.utils import timezone

WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")
INTERVAL = re.compile(r"([01]\d|2[0-3]):([0-5]\d)\s*[-–]\s*([01]\d|2[0-3]|24):([0-5]\d)")


def intervals(hours):
    """Half-open intervals in minutes. Split a visit across midnight into two days."""
    if not hours:
        return []
    result = []
    for part in hours.split(","):
        match = INTERVAL.fullmatch(part.strip())
        if not match:
            raise ValidationError("Введите интервалы через запятую, например 09:00–13:00, 14:00–18:00.")
        h, m, end_h, end_m = map(int, match.groups())
        start, end = h * 60 + m, end_h * 60 + end_m
        if start >= end or end > 1440 or (result and result[-1][1] > start):
            raise ValidationError("Проверьте границы интервалов. Закрытие в полночь обозначается 24:00.")
        result.append((start, end))
    return result


def last_in_month(day):
    return day.day + 7 > calendar.monthrange(day.year, day.month)[1]


def label(rows, day):
    weekly = {r.weekday: r for r in rows if r.on_date is None}
    row = next((r for r in rows if r.on_date == day), weekly.get(day.weekday()))
    if row is None:
        return "Выходной" if weekly else "Режим работы уточняется"
    if not row.hours or (row.skip_last and last_in_month(day)):
        return "Выходной"
    return "Круглосуточно" if intervals(row.hours) == [(0, 1440)] else row.hours


def matches(rows, first, last, start, end):
    """Bound even open-ended searches by checking each recurring weekday separately."""
    if (first and last and first > last) or end < start:
        return False

    def overlaps(hours):
        return any(a < end and b > start if start != end else a <= start < b for a, b in intervals(hours))

    exceptions = {r.on_date: r.hours for r in rows if r.on_date}
    for day, hours in exceptions.items():
        if (not first or day >= first) and (not last or day <= last) and overlaps(hours):
            return True

    # A finite set of exceptions cannot cancel a matching weekday in an unbounded interval.
    for row in rows:
        if row.on_date or not overlaps(row.hours):
            continue
        if not first or not last:
            return True
        offset = (row.weekday - first.weekday()) % 7
        while offset <= (last - first).days:
            day = first + timedelta(days=offset)
            if day not in exceptions and not (row.skip_last and last_in_month(day)):
                return True
            offset += 7
    return False


def matching_ids(queryset, first, last, start=0, end=1440):
    from .models import VisitingHours

    if not first and not last:
        first = timezone.localdate()
    grouped = defaultdict(list)
    candidates = queryset.filter(is_ongoing=True).order_by().values("pk")
    for row in VisitingHours.objects.filter(event_id__in=candidates).order_by():
        grouped[row.event_id].append(row)
    return [pk for pk, rows in grouped.items() if matches(rows, first, last, start, end)]


def timetable(rows, today):
    weekly = {r.weekday: r for r in rows if r.weekday is not None}
    if weekly:
        grouped = defaultdict(list)
        for weekday, name in enumerate(WEEKDAYS):
            row = weekly.get(weekday)
            hours = row.hours if row and row.hours else "Выходной"
            if row and row.skip_last:
                hours += " (кроме последнего такого дня месяца)"
            grouped[hours].append(name)
        for hours, names in grouped.items():
            yield ("Ежедневно" if len(names) == 7 else ", ".join(names)), hours
    for row in rows:
        if row.on_date and row.on_date >= today:
            yield row.on_date.strftime("%d.%m.%Y"), row.hours or "Выходной"
