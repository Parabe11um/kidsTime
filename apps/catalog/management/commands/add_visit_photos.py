"""Install a reviewed, offline photo batch for existing public Moscow visits."""

import json
from pathlib import Path
from urllib.parse import urlsplit

from django.core.files.base import File
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand
from django.db import connection, transaction

from apps.catalog.models import Event, EventImage, Venue
from .publish_visits import checked_photo_file, photo_stored, require


def prepare(folder, item):
    photo = item["photo"]
    source = urlsplit(photo["source"])
    license_url = urlsplit(photo["license_url"])
    require(
        source.scheme == "https" and source.netloc in {"commons.wikimedia.org", "www.mos.ru"}
        and license_url.scheme == "https" and license_url.netloc == "creativecommons.org"
        and photo["author"].strip() and photo["license"].strip() and photo["alt"].strip(),
        f'{item["slug"]} — проверьте источник, автора, описание и лицензию',
    )
    info = checked_photo_file(folder, photo["sha256"], item["slug"])
    fields = dict(alt_text=photo["alt"], source_url=photo["source"], author=photo["author"],
                  license_url=photo["license_url"], rights_note=photo["license"], is_cover=True)
    return item, info, fields


class Command(BaseCommand):
    help = "Добавить обложки по проверенному списку без замены фотографий. Без --apply только проверка."

    def add_arguments(self, parser):
        parser.add_argument("directory", type=Path, help="Каталог с photos.json и файлами по SHA-256")
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        folder, apply = options["directory"], options["apply"]
        plan = json.loads((folder / "photos.json").read_text(encoding="utf-8"))
        slugs = {item["slug"] for item in plan}
        require(slugs and len(slugs) == len(plan) == len({row["photo"]["sha256"] for row in plan}),
                "Пустая партия, повтор места или файла")
        batch = [prepare(folder, item) for item in plan]
        pending, copies, created = [], [], []
        try:
            with transaction.atomic():
                with connection.cursor() as cursor:
                    if apply:
                        cursor.execute("SET LOCAL lock_timeout='5s'")
                        names = ", ".join(connection.ops.quote_name(m._meta.db_table)
                                          for m in (Venue, Event, EventImage))
                        cursor.execute("LOCK TABLE " + names + " IN SHARE ROW EXCLUSIVE MODE")
                    else:
                        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                events = (Event.objects.visible()
                          .filter(is_ongoing=True, venue__is_published=True, source__parser_code="osm-moscow-family")
                          .select_related("venue").prefetch_related("images").in_bulk(slugs, field_name="slug"))
                require(len(events) == len(batch), "Одно из мест снято с публикации или не найдено")
                for item, info, fields in batch:
                    slug = item["slug"]
                    event = events[slug]
                    require(event.source_url == item["osm"] and event.title == item["title"]
                            and event.venue.address == item["address"], f"{slug} — проверьте адрес и название")
                    previous = list(event.images.all())
                    require(not event.cover_url, f"{slug} — уже задана ссылка на обложку")
                    if previous:
                        require(len(previous) == 1 and previous[0].image.name == info[1]
                                and all(getattr(previous[0], k) == v for k, v in fields.items())
                                and photo_stored(info), f"{slug} — существующие фото не изменены")
                        continue
                    image = EventImage(event=event, image=info[1], **fields)
                    image.full_clean()
                    pending.append(image)
                    if not photo_stored(info):
                        copies.append(info)
                if apply:
                    for path, name in copies:
                        with path.open("rb") as stream:
                            saved = default_storage.save(name, File(stream))
                        created.append(saved)
                        require(saved == name and photo_stored((path, name)), "Ошибка проверки сохранённого фото")
                    EventImage.objects.bulk_create(pending)
        except Exception:
            for name in created:
                if not EventImage.objects.filter(image=name).exists():
                    default_storage.delete(name)
            raise
        action = "ADDED" if apply else "WOULD_ADD"
        self.stdout.write(f"TOTAL={len(batch)} EXISTING={len(batch)-len(pending)} {action}={len(pending)}")
        self.stdout.write("VISIT_PHOTOS=OK")
