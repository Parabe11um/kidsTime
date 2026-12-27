from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.favorites.models import Favorite

from .models import Event, EventImage, PublicationStatus, Source


@override_settings(SHOW_DEMO_EVENTS=False)
class DemoVisibilityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=StringIO())
        cls.demo = Event.objects.get(slug="family-day-zaryadye")
        # A genuine listing can use the same venue and category as a demo.
        cls.real = Event.objects.create(
            title="Выставка", slug="exhibition", venue=cls.demo.venue,
            category=cls.demo.category, source=Source.objects.create(name="Программа парка"),
            status=PublicationStatus.PUBLISHED,
        )

    def test_seeded_events_are_kept_but_not_public(self):
        call_command("seed_demo", stdout=StringIO())
        self.assertEqual(Event.objects.count(), 13)
        self.assertEqual(list(Event.objects.visible()), [self.real])
        self.assertEqual(self.client.get(self.demo.get_absolute_url()).status_code, 404)
        self.assertEqual(self.client.get(reverse("catalog:event_calendar", args=[self.demo.slug])).status_code, 404)
        for url in (reverse("core:home"), reverse("catalog:event_list"), reverse("catalog:nearby"),
                    self.real.get_absolute_url()):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, self.real.title)
                self.assertNotContains(response, self.demo.get_absolute_url())
                self.assertNotContains(response, "/images/demo/")
        self.assertEqual(self.client.get(reverse("catalog:event_list"), {"q": self.demo.title}).context["result_count"], 0)
        with self.settings(SHOW_DEMO_EVENTS=True):
            self.assertEqual(Event.objects.visible().count(), 13)
            self.assertContains(self.client.get(self.demo.get_absolute_url()), self.demo.title)

    def test_renamed_demo_source_and_real_event_with_same_venue(self):
        Source.objects.filter(pk=self.demo.source_id).update(name="Учебные материалы")
        self.assertEqual(list(Event.objects.visible()), [self.real])

    def test_map_walks_and_saved_favorites(self):
        ids = {"ids": f"{self.demo.pk},{self.real.pk}"}
        for name in ("catalog:map_events_api", "catalog:walk_events_api"):
            data = self.client.get(reverse(name), ids).json()
            self.assertEqual([row["id"] for row in data["results"]], [self.real.pk])
        route = self.client.post(reverse("catalog:walk_random"), {"origin": {"lat": 55.75, "lng": 37.63}},
                                 content_type="application/json")
        self.assertEqual(route.json()["ids"], [])  # No partial route and no hidden demo stops.
        cards = reverse("favorites:cards")
        self.assertNotContains(self.client.get(cards, ids), self.demo.title)
        user = get_user_model().objects.create_user("reader")
        Favorite.objects.create(user=user, event=self.demo)
        self.client.force_login(user)
        self.assertNotContains(self.client.get(cards), self.demo.title)
        self.assertEqual(self.client.get(reverse("core:home")).context["account_favorite_ids"], [])
        self.assertEqual(self.client.post(reverse("favorites:toggle", args=[self.demo.pk])).status_code, 404)
        self.assertTrue(user.favorites.filter(event=self.demo).exists())

    def test_home_skips_empty_popular_and_selects_real_covers(self):
        home = reverse("core:home")
        response = self.client.get(home)
        self.assertNotContains(response, "home-popular")
        self.assertNotContains(response, "data-carousel-select=")
        with_cover = Event.objects.create(
            title="Парк", slug="park", venue=self.real.venue, category=self.real.category,
            source=self.real.source, status=PublicationStatus.PUBLISHED, is_ongoing=True,
        )
        EventImage.objects.create(event=with_cover, image="events/park.jpg", is_cover=True)
        self.assertEqual(self.client.get(home).context["spotlight_events"], [with_cover])
        Event.objects.filter(pk=with_cover.pk).update(is_featured=True)
        self.assertContains(self.client.get(home), "home-popular")
