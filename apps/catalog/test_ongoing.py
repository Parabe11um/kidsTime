import json
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.gis.geos import Point
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from .management.commands.publish_visits import digest_card
from .models import (
    Category, Event, EventSession, ImportedEvent, ImportedEventStatus, PublicationStatus,
    Source, Venue, VisitingHours,
)
from .opening import intervals
from .services.imports import ImportPromotionError, promote_imported_event
from .views import _apply_filters, _base_events


class VisitTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        place = Venue.objects.create(name="Сад", slug="garden", address="Москва", location=Point(37.6, 55.8))
        cls.event = Event.objects.create(
            title="Сад", slug="garden", is_ongoing=True, venue=place, status=PublicationStatus.PUBLISHED,
            source=Source.objects.create(name="Сайт"), category=Category.objects.create(name="Парки", slug="parks"),
        )
        VisitingHours.objects.create(event=cls.event, weekday=0, hours="10:00–13:00, 14:00–18:00")
        VisitingHours.objects.create(event=cls.event, weekday=6, hours="00:00–24:00")

    def included(self, **params):
        return _apply_filters(_base_events(), params).filter(pk=self.event.pk).exists()

    def test_overlap_break_and_closed_day(self):
        day = "2030-01-07"  # Monday
        self.assertTrue(self.included(date=day, time_from="09:30", time_until="10:15"))
        self.assertTrue(self.included(date=day, time_from="15:00", time_until="17:00"))
        self.assertFalse(self.included(date=day, time_from="13:00", time_until="14:00"))
        self.assertFalse(self.included(date=day, time_from="18:00"))
        self.assertFalse(self.included(date="2030-01-08"))
        self.assertTrue(self.included(date="2030-01-06", time_from="23:59"))
        self.assertTrue(self.included(time_from="20:00"))
        self.assertFalse(self.included(date_from=day, date_until="2030-01-08", time_from="20:00"))
        self.assertFalse(self.included(date_from=day, date_until="2030-01-01"))

    def test_closed_and_special_hours_override_week(self):
        VisitingHours.objects.create(event=self.event, on_date=date(2030, 1, 7))
        VisitingHours.objects.create(event=self.event, on_date=date(2030, 1, 8), hours="15:00-17:00")
        self.assertFalse(self.included(date="2030-01-07"))
        self.assertTrue(self.included(date="2030-01-08", time_from="16:00"))
        self.assertFalse(self.included(date_from="2030-01-07", date_until="2030-01-08", time_until="14:00"))
        self.assertTrue(self.included(date_from="2030-01-01", date_until="9999-12-31"))

    def test_last_week_of_month(self):
        self.event.visiting_hours.filter(weekday=0).update(skip_last=True)
        self.assertTrue(self.included(date="2030-01-21"))
        self.assertFalse(self.included(date="2030-01-28"))

    def test_unknowns_are_not_zero_or_always_open(self):
        self.event.visiting_hours.all().delete()
        self.assertTrue(self.included(category="parks"))
        for params in ({"age": "5"}, {"free": "1"}, {"max_price": "500"}, {"date": "2030-01-07"}):
            self.assertFalse(self.included(**params))
        response = self.client.get(self.event.get_absolute_url())
        self.assertContains(response, "Режим работы уточняется")
        for value in ("0+", "от 0 ₽", "None+", "Добавить в календарь"):
            self.assertNotContains(response, value)
        payload = self.client.get(reverse("catalog:map_events_api")).json()["results"][0]
        self.assertEqual((payload["age"], payload["price"]), ("", ""))
        self.assertEqual(self.client.get(reverse("catalog:map_events_api"), {"date": "2030-01-07"}).json()["count"], 0)

    def test_ordinary_events_can_coexist_but_no_session_for_visit(self):
        event = self.event
        with self.assertRaises(ValidationError):
            EventSession(event=event).clean()
        event.available_from = event.available_until = date(2030, 1, 1)
        with self.assertRaises(ValidationError):
            event.clean()
        Event.objects.create(slug="show", title="Спектакль", venue=event.venue, category=event.category,
                             source=event.source, status=PublicationStatus.PUBLISHED)
        self.assertEqual(_base_events().count(), 2)

    def test_invalid_rows(self):
        for hours in ("10:00-08:00", "09:00-24:30", "09:00-14:00,12:00-15:00", "утром"):
            with self.assertRaises(ValidationError):
                intervals(hours)
        with self.assertRaises(ValidationError):
            VisitingHours(event=self.event, weekday=1, on_date=date(2030, 1, 1)).full_clean()


class PublishVisitsTests(TransactionTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.source = Source.objects.create(name="Карта", parser_code="osm-moscow-family")
        Category.objects.create(slug="parks", name="Парки")
        self.plan = []
        for i in [1, 2]:
            slug = f"park-{i}"
            v = Venue.objects.create(name=slug, slug=slug, address=slug, location=Point(37.6, 55.7), is_published=False)
            card = dict(schema="kidstime.venue-card.v1", external_id=slug, venue_slug=slug, title=slug, address=slug,
                        latitude=55.7, longitude=37.6, category="parks", description="Сад", checked_on="2026-12-26",
                        source_url="https://example.org/", sources={"description": ["https://example.org/"]},
                        status_note=None, hours=None, price=None, photo=None, age=None, age_policy=None)
            ImportedEvent.objects.create(
                source=self.source, external_id=slug, title=slug, fingerprint=slug,
                normalized_payload={"venue_card": card, "venue_name": v.name, "address": v.address},
            )
            self.plan.append(dict(external_id=slug, venue_slug=slug, digest=digest_card(card), slug=f"visit-{slug}",
                                  week=[""] * 7, note=True, format="outdoor", review="Проверить" if i == 2 else ""))
        (self.folder / "plan.json").write_text(json.dumps(self.plan))

    def publish(self, apply=True):
        call_command("publish_visits", str(self.folder), apply=apply, stdout=StringIO())

    def test_preview_repeat_and_moderation(self):
        self.publish(False)
        self.assertFalse(Event.objects.exists())
        self.assertFalse(Venue.objects.filter(is_published=True).exists())
        self.publish()
        self.publish()
        self.assertEqual(_base_events().count(), 1)
        self.assertEqual(ImportedEvent.objects.get(external_id="park-2").status, ImportedEventStatus.REVIEW)
        self.assertFalse(Venue.objects.get(slug="park-2").is_published)
        self.assertEqual(ImportedEvent.objects.get(external_id="park-1").event, Event.objects.get())
        self.assertIsNone(Event.objects.get().price_from)

    def test_never_replace_edits_or_promote_to_fake_event(self):
        q = ImportedEvent.objects.get(external_id="park-1")
        with self.assertRaises(ImportPromotionError):
            promote_imported_event(q)
        q.normalized_payload["venue_card"]["price"] = "Изменено"
        q.save()
        with self.assertRaises(CommandError):
            self.publish()
        self.assertFalse(Event.objects.exists())

    def test_late_failure_rolls_back(self):
        with patch.object(ImportedEvent.objects, "bulk_update", side_effect=RuntimeError("test")):
            with self.assertRaises(RuntimeError):
                self.publish()
        self.assertFalse(Event.objects.exists())
        self.assertFalse(Venue.objects.filter(is_published=True).exists())
        self.assertEqual(ImportedEvent.objects.filter(status=ImportedEventStatus.NEW).count(), 2)
