import hashlib
import json
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.gis.geos import Point
from django.core.management import call_command, CommandError
from django.test import TransactionTestCase
from django.urls import reverse
from PIL import Image

from .models import Category, Event, EventImage, PublicationStatus, Source, Venue


class VisitPhotosTests(TransactionTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.media = self.root / "media"
        self.enterContext(self.settings(MEDIA_ROOT=self.media))
        self.venue = Venue.objects.create(name="Сад", slug="garden", address="Москва", location=Point(37.6, 55.8))
        self.event = Event.objects.create(
            title="Сад", slug="garden", is_ongoing=True, venue=self.venue, status=PublicationStatus.PUBLISHED,
            category=Category.objects.create(name="Парки", slug="parks"),
            source=Source.objects.create(name="Карта", parser_code="osm-moscow-family"),
            source_url="https://www.openstreetmap.org/way/1", visit_sources={"Вход": ["https://example.org/data"]},
        )
        stream = BytesIO()
        Image.new("RGB", (25, 16)).save(stream, "PNG")
        data = stream.getvalue()
        self.digest = hashlib.sha256(data).hexdigest()
        (self.root / self.digest).write_bytes(data)
        self.photo = dict(author="Светлов Иван", source="https://commons.wikimedia.org/wiki/File:City_garden.jpg",
                          license="CC BY 3.0", license_url="https://creativecommons.org/licenses/by/3.0/",
                          alt="Вход в сад", sha256=self.digest)
        self.item = dict(slug=self.event.slug, osm=self.event.source_url, title=self.event.title,
                         address=self.venue.address, photo=self.photo)
        self.credits = reverse("catalog:photo_credits")

    def install(self, apply=True):
        (self.root / "photos.json").write_text(json.dumps([self.item]))
        out = StringIO()
        call_command("add_visit_photos", str(self.root), apply=apply, stdout=out)
        return out.getvalue()

    def test_check_repeat_and_preserve_original(self):
        self.assertIn("WOULD_ADD=1", self.install(False))
        self.assertFalse(self.media.exists())
        self.assertFalse(EventImage.objects.exists())
        self.assertIn("ADDED=1", self.install())
        self.assertIn("EXISTING=1 ADDED=0", self.install())
        cover = self.event.images.get()
        self.assertTrue(cover.is_cover)
        self.photo["author"] = "Другой автор"
        with self.assertRaises(CommandError):
            self.install()
        self.assertEqual(self.event.images.get().author, "Светлов Иван")

    def test_reject_mismatch_missing_rights_corrupt_file_and_hidden_venue(self):
        for key in ("address", "osm", "title"):
            with patch.dict(self.item, {key: "другое место"}), self.assertRaises(CommandError):
                self.install()
        for key in ("author", "license_url", "source"):
            with patch.dict(self.photo, {key: ""}), self.assertRaises(CommandError):
                self.install()
        Venue.objects.update(is_published=False)
        with self.assertRaises(CommandError):
            self.install()
        Venue.objects.update(is_published=True)
        (self.root / self.digest).write_bytes(b"bad")
        with self.assertRaises(CommandError):
            self.install()
        self.assertFalse(self.media.exists())
        self.assertFalse(EventImage.objects.exists())

    def test_rollback_removes_only_new_files(self):
        with patch.object(EventImage.objects, "bulk_create", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.install()
        self.assertFalse(list(self.media.rglob("*.png")))
        self.assertFalse(EventImage.objects.exists())

    def test_public_credits_and_detail(self):
        detail = self.event.get_absolute_url()
        self.assertNotContains(self.client.get(detail), "#photo-garden")
        self.install()
        page = self.client.get(detail)
        for text in ("Источники данных", "Место на OpenStreetMap", self.photo["author"], "example.org/data"):
            self.assertNotContains(page, text)
        self.assertContains(page, self.credits + "#photo-garden")
        self.assertContains(page, "https://www.openstreetmap.org/copyright")
        page = self.client.get(self.credits)
        for text in ('id="photo-garden"', "City garden.jpg", "Светлов Иван", self.photo["source"], self.photo["license_url"]):
            self.assertContains(page, text)
        EventImage.objects.update(source_url="https://www.mos.ru/news/item/10/")
        self.assertContains(self.client.get(self.credits), "Вход в сад")
        Venue.objects.update(is_published=False)
        self.assertNotContains(self.client.get(self.credits), "Светлов Иван")
        Venue.objects.update(is_published=True)
        Event.objects.update(status=PublicationStatus.DRAFT)
        self.assertNotContains(self.client.get(self.credits), "Светлов Иван")

    def test_ordinary_event_maintains_original_link(self):
        Event.objects.update(is_ongoing=False)
        self.assertContains(self.client.get(self.event.get_absolute_url()), "Информация из первоисточника")
