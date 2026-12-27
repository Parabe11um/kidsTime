import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Category, Event, EventSession, Organizer, PublicationStatus, Source, Venue, VisitingHours
from .services.random_walk import nearby_triple
from .services.routing import RoutingUnavailable


@override_settings(YANDEX_ROUTER_API_KEY="private-routing-key", YANDEX_GEOCODER_API_KEY="private-geocoder-key")
class WalkRoutingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        category = Category.objects.create(name="Музеи", slug="museums")
        organizer = Organizer.objects.create(name="Музей")
        source = Source.objects.create(name="Проверенный источник")
        cls.events = []
        for i, (lng, lat) in enumerate(((37.6, 55.7), (37.65, 55.75))):
            venue = Venue.objects.create(name=f"Место {i}", slug=f"place-{i}", address=f"Москва, адрес {i}", location=Point(lng, lat, srid=4326))
            cls.events.append(Event.objects.create(title=f"Событие {i}", slug=f"event-{i}", category=category, organizer=organizer, source=source, venue=venue, status=PublicationStatus.PUBLISHED))

    def request(self, body=None, client=None):
        if body is None:
            body = {"ids": [event.pk for event in self.events], "mode": "walking"}
        return (client or self.client).post(reverse("catalog:walk_route_times"), data=json.dumps(body), content_type="application/json")

    def test_page_keeps_origin_controls_without_travel_time_ui_or_private_keys(self):
        response = self.client.get(reverse("catalog:walk_builder"))
        self.assertContains(response, 'data-origin-search')
        self.assertContains(response, 'data-walk-locate')
        self.assertContains(response, 'data-walk-origin-open')
        self.assertContains(response, 'data-walk-random')
        for removed in (
            'data-times-endpoint', 'data-routing-enabled',
            'data-walk-time-note', 'data-walk-times-retry',
            'Уточнить время', 'Обновить время',
            'data-walk-mode', 'Способ передвижения',
        ):
            with self.subTest(removed=removed):
                self.assertNotContains(response, removed)
        self.assertNotContains(response, "private-routing-key")
        self.assertNotContains(response, "private-geocoder-key")

    def test_random_walk_selects_exactly_three_distinct_nearby_public_venues(self):
        first = self.events[0]
        first.is_featured = True
        first.save(update_fields=["is_featured"])
        events = []
        for index, (lng, published, past) in enumerate((
            (37.601, True, False), (37.609, True, False), (37.615, False, False),
            (37.612, True, True), (38.6, True, False),
        )):
            venue = Venue.objects.create(
                name=f"Площадка {index}", slug=f"random-place-{index}", address="Москва",
                location=Point(lng, 55.705, srid=4326), is_published=published,
            )
            event = Event.objects.create(
                title=f"Мероприятие {index}", slug=f"random-event-{index}", venue=venue,
                category=first.category, source=first.source, organizer=first.organizer,
                status=PublicationStatus.PUBLISHED,
            )
            if past:
                EventSession.objects.create(event=event, starts_at=timezone.now() - timedelta(days=1))
            events.append(event)
        Event.objects.create(
            title="Другое событие в том же месте", slug="duplicate-venue", venue=first.venue,
            category=first.category, source=first.source, organizer=first.organizer,
            status=PublicationStatus.PUBLISHED,
        )
        response = self.client.post(
            reverse("catalog:walk_random"), {"origin": {"lat": 55.72, "lng": 37.62}},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        ids = response.json()["ids"]
        self.assertEqual(len(ids), 3)
        self.assertEqual(set(ids), {first.pk, events[0].pk, events[1].pk})
        self.assertEqual(Event.objects.filter(pk__in=ids).values("venue_id").distinct().count(), 3)

    def test_personal_points_require_current_account_and_csrf(self):
        url = reverse("catalog:personal_points_key")
        self.assertEqual(self.client.post(url).status_code, 401)
        self.assertEqual(self.client.get(url).status_code, 405)
        first = get_user_model().objects.create_user("alice")
        second = get_user_model().objects.create_user("bob")
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(first)
        self.assertEqual(csrf.post(url).status_code, 403)
        self.client.force_login(first)
        result = self.client.post(url)
        self.assertIn("no-store", result["Cache-Control"])
        self.assertEqual(result.json()["owner"], str(first.pk))
        self.client.logout()
        self.assertEqual(self.client.post(url).status_code, 401)
        self.client.force_login(second)
        self.assertNotEqual(self.client.post(url).json()["key"], result.json()["key"])
        self.client.force_login(first)
        self.assertEqual(self.client.post(url).json(), result.json())

    def test_no_partial_coincident_or_stretched_triples(self):
        a, b, c = (1, (37.6, 55.70)), (2, (37.6, 55.71)), (3, (37.6, 55.72))
        self.assertEqual(nearby_triple([a, b]), [])
        self.assertEqual(nearby_triple([a, b, c]), [])  # The two endpoints are over 2 km apart.
        self.assertEqual(nearby_triple([a, b, (4, a[1])]), [])
        d = (4, (37.6, 55.715))
        self.assertEqual(nearby_triple([a, b, d], origin=a[1]), [])
        self.assertEqual(nearby_triple([c, b, d], origin=a[1]), [2, 4, 3])

    def test_random_without_origin_uses_public_visits_with_remaining_hours(self):
        first = self.events[0]
        ids = []
        for i in range(3):
            venue = Venue.objects.create(name=f"Парк {i}", slug=f"park-{i}", address="Москва",
                                         location=Point(37.61 + i / 1000, 55.75))
            event = Event.objects.create(title=f"Парк {i}", slug=f"garden-{i}", venue=venue,
                                         category=first.category, source=first.source, is_ongoing=True,
                                         status=PublicationStatus.PUBLISHED)
            ids.append(event.pk)
            hours = VisitingHours.objects.create(event=event, on_date=timezone.localdate(), hours="00:00–24:00")
        url = reverse("catalog:walk_random")

        def route(start=None):
            return self.client.post(url, {"origin": start}, content_type="application/json").json()["ids"]

        self.assertEqual(set(route()), set(ids))
        self.assertEqual(route({"lng": 35, "lat": 55}), [])
        self.assertEqual(route({"lng": 37.61, "lat": 55.75}), [])
        hours.hours = ""
        hours.save()
        self.assertEqual(route(), [])

    def test_random_walk_checks_method_csrf_and_coordinates(self):
        url = reverse("catalog:walk_random")
        valid = {"origin": {"lat": 10, "lng": 10}}
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(Client(enforce_csrf_checks=True).post(url, valid, content_type="application/json").status_code, 403)
        for body in ({}, {"origin": {"lat": 91, "lng": 37}}, {"origin": {"lat": 10**400, "lng": 37}}):
            with self.subTest(body=body):
                self.assertEqual(self.client.post(url, body, content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(url, valid, content_type="application/json").json(), {"ids": []})

    @patch("apps.catalog.routing_views.route_legs", return_value=[{"seconds": 2700, "meters": 3000}, {"seconds": 600, "meters": 700}])
    def test_origin_and_selected_order_are_kept_and_response_is_private(self, calculate):
        a, b = self.events
        response = self.request({"ids": [b.pk, a.pk], "origin": {"lat": 55.72, "lng": 37.62}, "mode": "transit"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([(leg["from_id"], leg["to_id"]) for leg in response.json()["legs"]], [("origin", str(b.pk)), (str(b.pk), str(a.pk))])
        self.assertEqual(calculate.call_args.args[:2], ([{"lat": 55.72, "lng": 37.62}, {"lat": 55.75, "lng": 37.65}, {"lat": 55.7, "lng": 37.6}], "transit"))
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("private-routing-key", response.content.decode())

    @patch("apps.catalog.routing_views.route_legs")
    def test_invalid_requests_never_call_the_provider(self, calculate):
        ids = [event.pk for event in self.events]
        for body in (
            [], {"ids": ids, "mode": {}}, {"ids": [True, ids[0]]}, {"ids": [ids[0], ids[0]]},
            {"ids": [ids[0]]}, {"ids": ids * 5}, {"ids": ["9" * 100]},
            {"ids": ids, "origin": {"lat": True, "lng": 37}},
            {"ids": ids, "origin": {"lat": float("nan"), "lng": 37}},
            {"ids": ids, "origin": {"lat": 91, "lng": 37}},
        ):
            with self.subTest(body=body):
                self.assertEqual(self.request(body).status_code, 400)
        self.assertEqual(self.client.post(reverse("catalog:walk_route_times"), data="{bad", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.get(reverse("catalog:walk_route_times")).status_code, 405)
        calculate.assert_not_called()

    @patch("apps.catalog.routing_views.route_legs")
    def test_hidden_expired_or_unlocated_places_cannot_be_routed(self, calculate):
        event = self.events[0]
        event.status = PublicationStatus.DRAFT
        event.save(update_fields=["status"])
        self.assertEqual(self.request().status_code, 409)
        event.status = PublicationStatus.PUBLISHED
        event.available_until = timezone.localdate() - timedelta(days=1)
        event.save(update_fields=["status", "available_until"])
        self.assertEqual(self.request().status_code, 409)
        event.available_until = None
        event.save(update_fields=["available_until"])
        event.venue.is_published = False
        event.venue.save(update_fields=["is_published"])
        self.assertEqual(self.request().status_code, 409)
        event.venue.is_published = True
        event.venue.location = None
        event.venue.save(update_fields=["is_published", "location"])
        self.assertEqual(self.request().status_code, 409)
        calculate.assert_not_called()

    @patch("apps.catalog.routing_views.route_legs", return_value=[{"seconds": 10, "meters": 12}])
    def test_csrf_is_required_for_anonymous_calculations(self, calculate):
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(self.request(client=client).status_code, 403)
        calculate.assert_not_called()
        client.get(reverse("catalog:walk_builder"))
        response = client.post(reverse("catalog:walk_route_times"), data=json.dumps({"ids": [event.pk for event in self.events]}), content_type="application/json", HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value)
        self.assertEqual(response.status_code, 200)

    @patch("apps.catalog.routing_views.route_legs", return_value=[{"seconds": 10, "meters": 12}])
    def test_shared_rate_limit_stops_paid_provider_calls(self, calculate):
        for _ in range(20):
            self.assertEqual(self.request().status_code, 200)
        response = self.request()
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "3600")
        self.assertEqual(calculate.call_count, 20)

    @override_settings(YANDEX_ROUTER_API_KEY="", YANDEX_GEOCODER_API_KEY="")
    @patch("apps.catalog.routing_views.route_legs")
    def test_unconfigured_provider_keeps_origin_controls_available(self, calculate):
        self.assertEqual(self.request().status_code, 503)
        response = self.client.get(reverse("catalog:walk_builder"))
        self.assertNotContains(response, 'data-times-endpoint')
        self.assertContains(response, 'data-walk-locate')
        self.assertContains(response, 'data-walk-origin-open')
        self.assertNotContains(response, 'data-origin-search')
        calculate.assert_not_called()

    @patch("apps.catalog.routing_views.route_legs", side_effect=RoutingUnavailable("private-routing-key"))
    def test_provider_error_is_sanitized_without_fabricated_durations(self, calculate):
        response = self.request()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"error": "routing_unavailable"})
        self.assertIn("no-store", response["Cache-Control"])

    @patch("apps.catalog.routing_views.geocode", return_value=[{"lat": 55.7, "lng": 37.6, "label": "Москва, адрес 1"}])
    def test_forward_and_reverse_geocoding_use_private_server_key(self, resolve):
        url = reverse("catalog:walk_geocode")
        response = self.client.post(url, data=json.dumps({"query": "Москва, адрес 1"}), content_type="application/json")
        self.assertEqual(response.status_code, 200)
        resolve.assert_called_with("Москва, адрес 1", "private-geocoder-key", reverse=False)
        response = self.client.post(url, data=json.dumps({"point": {"lat": 55.7, "lng": 37.6}}), content_type="application/json")
        resolve.assert_called_with("37.600000,55.700000", "private-geocoder-key", reverse=True)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("private-geocoder-key", response.content.decode())
