"""Publish an explicitly reviewed batch of venue_card records, never arbitrary queue rows."""

import hashlib
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from django.core.files.base import File
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone
from PIL import Image

from apps.catalog.models import (
    Category, Event, EventImage, ImportedEvent, ImportedEventStatus, PublicationStatus,
    Source, Venue, VisitingHours,
)


def require(ok, message):
    if not ok:
        raise CommandError(str(message))


def digest_card(card):
    clean = {k: v for k, v in card.items() if k != "venue_slug"}
    data = json.dumps(clean, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def photo_info(directory, card):
    photo = card["photo"]
    if not photo:
        return None
    require(photo.get("author") and photo.get("license") and photo.get("license_url")
            and photo["source"].startswith("https://commons.wikimedia.org/"), "Проверьте права на фото")
    return checked_photo_file(directory, photo["sha256"], card["id"])


def checked_photo_file(directory, digest, label):
    require(re.fullmatch("[0-9a-f]{64}", digest), "Некорректная контрольная сумма")
    # The file name comes from the approved digest, never from a network URL or a supplied path.
    path = directory / digest
    with path.open("rb") as f:
        require(hashlib.file_digest(f, "sha256").hexdigest() == digest, f"Другое фото для {label}")
        with Image.open(f) as im:
            extension = {"JPEG": "jpg", "WEBP": "webp", "PNG": "png"}.get(im.format)
            require(extension and im.width * im.height <= 25_000_000, "Неподдерживаемое изображение")
            im.verify()
    return path, f"events/visits/{digest}.{extension}"


def photo_stored(info):
    path, name = info
    if not default_storage.exists(name):
        return False
    with default_storage.open(name, "rb") as f:
        require(hashlib.file_digest(f, "sha256").hexdigest() == path.name, "Повреждён файл обложки")
    return True


def visit_sources(card):
    titles = {"description": "Описание", "hours": "Часы работы", "age": "Правила посещения",
              "age_policy": "Условия для детей", "price": "Билеты"}
    return {title: card["sources"][key] for key, title in titles.items() if card.get(key)}


def prepare_visit(card, spec, venue, source, category, info):
    stamp = timezone.make_aware(datetime.strptime(card["checked_on"], "%Y-%m-%d"))
    amount = spec.get("price")
    event = Event(
        slug=spec["slug"], title=card["title"], venue=venue, category=category, source=source,
        source_url=card["source_url"], last_verified_at=stamp, is_ongoing=True,
        status=PublicationStatus.PUBLISHED, short_description=card["description"][:300],
        description=card["description"], activity_format=spec["format"],
        ticket_notes=card["price"] or "", hours_note=(card["hours"] or "") if spec["note"] else "",
        children_notes="\n\n".join(filter(None, (card["age"], card["age_policy"]))),
        visit_sources=visit_sources(card), price_from=amount, is_free=amount == 0,
    )
    event.full_clean()
    hours = []
    for day, period in enumerate(spec["week"]):
        if period:
            row = VisitingHours(event=event, weekday=day, hours=period, skip_last=day == spec.get("skip_last"))
            row.full_clean(exclude=["event"])
            hours.append(row)
    cover = None
    if info:
        photo = card["photo"]
        cover = EventImage(event=event, image=info[1], is_cover=True, alt_text=card["title"][:255],
                           source_url=photo["source"], author=photo["author"], license_url=photo["license_url"],
                           rights_note=photo["license"])
        cover.full_clean(exclude=["event"])
    return event, hours, cover


class Command(BaseCommand):
    help = "Публикация проверенных постоянных посещений. По умолчанию только проверка."

    def add_arguments(self, parser):
        parser.add_argument("directory", type=Path, help="Каталог с plan.json и проверенными файлами фото")
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        folder, apply = options["directory"], options["apply"]
        plan = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
        specs = {spec["external_id"]: spec for spec in plan}
        require(specs and len(specs) == len(plan), "Повторы или пустая партия")
        created_files = []
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    if apply:
                        cursor.execute("SET LOCAL lock_timeout='5s'")
                        tables = (Venue, ImportedEvent, Event, VisitingHours, EventImage)
                        names = ", ".join(connection.ops.quote_name(m._meta.db_table) for m in tables)
                        cursor.execute("LOCK TABLE " + names + " IN SHARE ROW EXCLUSIVE MODE")
                    else:
                        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                result = self.process(specs, folder, apply, created_files)
        except Exception:
            # The transaction rolled back. Never remove any pre-existing media.
            for name in created_files:
                if not EventImage.objects.filter(image=name).exists():
                    default_storage.delete(name)
            raise
        self.stdout.write("MODE=" + ("APPLY" if apply else "CHECK"))
        self.stdout.write(" ".join(f"{key}={result[key]}" for key in
                          ("TOTAL", "ELIGIBLE", "REVIEW", "PHOTOS", "EXISTING", "WOULD_PUBLISH", "PUBLISHED")))
        self.stdout.write("VISITS=OK")

    def process(self, specs, folder, apply, created_files):
        items = ImportedEvent.objects.filter(normalized_payload__venue_card__external_id__in=list(specs))
        cards = [(q, q.normalized_payload["venue_card"]) for q in items]
        require(len(cards) == len(specs) == len({c["external_id"] for _, c in cards}), "Состав партии изменился")
        venues = Venue.objects.in_bulk([c["venue_slug"] for _, c in cards], field_name="slug")
        require(len(venues) == len(cards), "Повтор или отсутствие площадки")
        categories = Category.objects.filter(is_active=True).in_bulk(field_name="slug")
        source = Source.objects.get(parser_code="osm-moscow-family")
        existing = {e.venue_id: e for e in Event.objects.filter(
            venue__in=venues.values(), is_ongoing=True
        ).prefetch_related("images")}
        other_live = set(Event.objects.filter(venue__in=venues.values(), status=PublicationStatus.PUBLISHED,
                                              is_ongoing=False).values_list("venue_id", flat=True))
        stats = Counter(TOTAL=len(cards))
        changed, ready, images, hours, publish, copies = [], [], [], [], [], []
        for q, c in cards:
            key = c["external_id"]
            s, v = specs[key], venues[c["venue_slug"]]
            mid = re.fullmatch(r"mosbilet-([0-9]+)", q.external_id) if s.get("museum_queue") else None
            expected_slug = "mosbilet-place-" + mid[1] if mid else s["venue_slug"]
            require(c["schema"] == "kidstime.venue-card.v1" and digest_card(c) == s["digest"]
                    and v.slug == expected_slug and v.location and v.location.srid == 4326
                    and abs(v.location.x - c["longitude"]) < 1e-8 and abs(v.location.y - c["latitude"]) < 1e-8
                    and not q.validation_errors, f"{key} Изменились карточка или координаты")
            payload = q.normalized_payload
            require((v.name, v.address) == (payload.get("venue_name", "").strip(), payload.get("address", "").strip()),
                    f"{key} Изменилось место")
            # A real museum event shares its venue, but must keep its own ticket, status and event link.
            separate = s.get("museum_queue")
            if separate:
                require(q.pk == separate and q.source_id == 2, f"{key} Проверьте музейную запись")
            else:
                require(q.source_id == source.pk and q.external_id == key, f"{key} Изменился источник")
            prior = existing.get(v.pk)
            if s.get("review"):
                require(not prior and not v.is_published and not q.event_id and not separate
                        and q.status in (ImportedEventStatus.NEW, ImportedEventStatus.REVIEW),
                        f"{key} Проверьте решение редактора")
                stats["REVIEW"] += 1
                if q.status == ImportedEventStatus.NEW:
                    q.status = ImportedEventStatus.REVIEW
                    q.normalized_payload = {**payload, "visit_review_reason": s["review"]}
                    changed.append(q)
                continue
            require(not c["status_note"] and c["category"] in categories and len(s["week"]) == 7
                    and (not any(s["week"]) or c["hours"]) and (s.get("price") is None or c["price"]),
                    f"{key} Требуется проверка")
            info = photo_info(folder, c)
            stats["PHOTOS"] += int(bool(info))
            stats["ELIGIBLE"] += 1
            if prior:
                require(prior.slug == s["slug"] and prior.status == PublicationStatus.PUBLISHED and v.is_published
                        and (separate or (q.event_id == prior.pk and q.status == ImportedEventStatus.IMPORTED)),
                        f"{key} Не перезаписываем существующее посещение")
                if info:
                    require(any(i.image.name == info[1] for i in prior.images.all()) and photo_stored(info),
                            f"{key} Проверьте сохранённую фотографию")
                stats["EXISTING"] += 1
                continue
            require(not v.is_published and not q.event_id and q.status == ImportedEventStatus.NEW
                    and v.pk not in other_live, f"{key} Статус изменился")
            if not separate:
                require(v.name == c["title"] and v.address == c["address"]
                        and payload.get("description") in (None, "", c["description"]),
                        f"{key} Проверьте редакторские изменения")
            event, rows, cover = prepare_visit(c, s, v, source, categories[c["category"]], info)
            if cover:
                images.append(cover)
                if not photo_stored(info):
                    copies.append(info)
            ready.append(event)
            hours.extend(rows)
            publish.append(v.pk)
            if not separate:
                q.event = event
                q.status = ImportedEventStatus.IMPORTED
                changed.append(q)
        stats["PUBLISHED" if apply else "WOULD_PUBLISH"] = len(ready)
        if not apply:
            return stats
        for path, name in copies:
            with path.open("rb") as f:
                saved = default_storage.save(name, File(f))
            created_files.append(saved)
            require(saved == name and photo_stored((path, name)), "Не удалось записать фото")
        Event.objects.bulk_create(ready)
        VisitingHours.objects.bulk_create(hours)
        EventImage.objects.bulk_create(images)
        if changed:
            for q in changed:
                q.updated_at = timezone.now()
            count = ImportedEvent.objects.bulk_update(changed, ["event", "status", "normalized_payload", "updated_at"],
                                                       batch_size=40)
            require(count == len(changed), "Не все записи очереди обновлены")
        count = Venue.objects.filter(pk__in=publish, is_published=False).update(is_published=True)
        require(count == len(ready), "Не все площадки обновлены")
        public = Event.objects.visible().filter(venue__in=venues.values(), venue__is_published=True, is_ongoing=True)
        require(public.count() == stats["ELIGIBLE"] and public.filter(sessions__isnull=False).count() == 0,
                "Проверка видимости не пройдена")
        require(public.filter(images__is_cover=True).count() == stats["PHOTOS"], "Не все обложки доступны")
        return stats
