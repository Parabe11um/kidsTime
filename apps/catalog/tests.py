import io
import json
import tempfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.gis.geos import Point
from django.contrib.staticfiles import finders
from django.core.management import call_command
from django.test import TestCase
from django.test.utils import override_settings
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from .demo_media import DEMO_COVER_IMAGES
from .models import (
    Category,
    Event,
    EventImage,
    ImportedEvent,
    ImportedEventStatus,
    ImportRun,
    PublicationStatus,
    Source,
    Venue,
)
from .services.imports import ImportPromotionError, promote_imported_event


@override_settings(SHOW_DEMO_EVENTS=True)
class PublicPagesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from django.core.management import call_command

        call_command("seed_demo", verbosity=0)

    def test_home_page_uses_catalog_data(self):
        response = self.client.get(reverse("core:home"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Куда пойти с детьми в Москве")
        self.assertContains(response, 'class="mobile-hero release-search-header"')
        self.assertContains(response, 'class="home-overview"')
        self.assertContains(response, 'class="hero-calendar"')
        self.assertContains(response, 'aria-label="Открыть фильтры"', count=2)
        self.assertContains(response, 'class="weather-card__temperature"')
        self.assertContains(response, f'href="{reverse("catalog:walk_builder")}?random=1"')
        self.assertNotContains(response, "25°")
        self.assertContains(response, "Случайный маршрут")
        html = response.content.decode()
        self.assertContains(response, "Создать маршрут", count=1)
        self.assertContains(response, "random-route-sticker", count=1)
        self.assertLess(html.index("home-create-route"), html.index("hero-calendar"))
        self.assertLess(html.index('class="home-feed"'), html.index("data-carousel"))
        self.assertLess(html.index("data-carousel"), html.index("<footer"))
        self.assertContains(response, "data-carousel-select=", count=3)
        self.assertNotContains(response, "По погоде")
        self.assertNotContains(response, 'class="route-preview"')
        self.assertContains(response, "event-card--compact")
        self.assertContains(response, Event.objects.first().title)

    def test_home_collections_have_enough_distinct_demo_events(self):
        response = self.client.get(reverse("core:home"))
        popular = response.context["popular_events"]
        recommended = response.context["recommended_events"]

        self.assertEqual(len(popular), 7)
        self.assertEqual(len({event.pk for event in popular}), 7)
        self.assertTrue(all(event.is_featured for event in popular))
        self.assertEqual(len(recommended), 6)
        self.assertEqual(len({event.pk for event in recommended}), 6)
        self.assertTrue(all(event.is_recommended for event in recommended))

    def test_nearby_collection_and_map_use_the_same_radius(self):
        events = list(Event.objects.order_by("pk")[:3])
        for event, longitude in zip(events, (8.03, 8.01, 8.9), strict=True):
            Venue.objects.filter(pk=event.venue_id).update(location=Point(longitude, 4, srid=4326))
        params = {"lat": "4", "lng": "8"}
        nearby = reverse("catalog:nearby")
        expected = [
            *Event.objects.filter(venue_id=events[1].venue_id).order_by("title", "pk"),
            *Event.objects.filter(venue_id=events[0].venue_id).order_by("title", "pk"),
        ]

        response = self.client.get(nearby, params)
        self.assertEqual(list(response.context["events"]), expected)
        self.assertContains(response, "Ваше местоположение")
        map_response = self.client.get(response.context["map_url"])
        self.assertEqual(map_response.context["back_url"], reverse("catalog:nearby", query={"lat": "4.0", "lng": "8.0"}))
        markers = self.client.get(reverse("catalog:map_events_api"), {**params, "collection": "nearby"})
        self.assertCountEqual([marker["id"] for marker in markers.json()["results"]], [event.pk for event in expected])

        fallback = self.client.get(nearby, {"lat": "nan", "lng": "181"})
        self.assertContains(fallback, "Москва, центр")
        self.assertEqual(fallback.context["map_url"], reverse("catalog:event_map", query={"collection": "nearby"}))

    def test_popular_collection_only_lists_visible_featured_events(self):
        Event.objects.update(is_featured=False)
        featured, draft = list(Event.objects.order_by("pk")[:2])
        Event.objects.filter(pk=featured.pk).update(is_featured=True)
        Event.objects.filter(pk=draft.pk).update(is_featured=True, status=PublicationStatus.DRAFT)

        response = self.client.get(reverse("catalog:popular"))
        self.assertEqual(list(response.context["events"]), [featured])
        response_map = self.client.get(response.context["map_url"])
        self.assertEqual(response_map.context["back_url"], reverse("catalog:popular"))
        markers = self.client.get(reverse("catalog:map_events_api"), {"collection": "popular"})
        self.assertEqual([marker["id"] for marker in markers.json()["results"]], [featured.pk])

        search_params = {"collection": "popular", "q": "музей"}
        search_map = self.client.get(reverse("catalog:event_map"), search_params)
        self.assertEqual(search_map.context["back_url"], reverse("catalog:event_list", query=search_params))

    def test_mobile_navigation_uses_figma_icons(self):
        response = self.client.get(reverse("core:home"))

        self.assertEqual(response.status_code, 200)
        for asset in (
            "icons/navigation/dashboard.svg", "icons/navigation/route.svg",
            "icons/bottom-nav/point.svg", "icons/bottom-nav/search.svg", "icons/bottom-nav/profile.svg",
        ):
            self.assertIsNotNone(finders.find(asset))

        for icon in ("dashboard", "search", "profile"):
            self.assertContains(response, f"bottom-nav__icon--{icon}")

        self.assertContains(response, "icons/bottom-nav/point")
        self.assertContains(response, 'aria-label="Маршрут на день"')
        self.assertContains(response, reverse("core:profile"))

        html = response.content.decode()
        bottom_nav = html[html.index('<nav class="bottom-nav"') :]
        bottom_nav = bottom_nav[: bottom_nav.index("</nav>")]
        for legacy_glyph in ("⌂", "▦", "●", "♡", "⌁"):
            self.assertNotIn(legacy_glyph, bottom_nav)

    def test_catalog_cards_link_to_details_where_route_actions_remain_available(self):
        event = Event.objects.first()
        event.venue.location = Point(37.6176, 55.7558, srid=4326)
        event.venue.save(update_fields=("location",))

        response = self.client.get(reverse("catalog:event_list"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, event.get_absolute_url())
        self.assertNotContains(response, 'class="event-card__actions"')
        detail = self.client.get(event.get_absolute_url())
        self.assertContains(detail, f'data-walk-button="{event.pk}"')
        self.assertContains(detail, "rtext=~55.7558%2C37.6176")

    def test_home_week_starts_on_monday_across_month_boundary(self):
        with patch("apps.core.views.timezone.localdate", return_value=date(2026, 11, 1)):
            response = self.client.get(reverse("core:home"))
        days = response.context["days"]
        self.assertEqual([day["weekday"] for day in days[:7]], ["пн", "вт", "ср", "чт", "пт", "сб", "вс"])
        self.assertEqual(days[0]["date"], "2026-10-26")
        self.assertEqual([day["date"] for day in days if day["is_today"]], ["2026-11-01"])
        self.assertEqual(days[7]["date"], "2026-11-02")

    def test_permanent_place_shows_price_without_an_invented_schedule(self):
        event = Event.objects.first()
        event.sessions.all().delete()
        event.available_from = event.available_until = None
        event.save(update_fields=["available_from", "available_until"])
        response = self.client.get(event.get_absolute_url())
        html = response.content.decode()
        schedule = html.split('<div class="detail-mobile-schedule">', 1)[1].split("</section>", 1)[0]
        self.assertIn("Стоимость", schedule)
        self.assertNotIn("Расписание", schedule)
        self.assertNotIn("Уточняется", schedule)

    def test_home_feed_has_distinct_new_and_free_collections(self):
        event = Event.objects.first()
        Event.objects.update(is_free=False)
        Event.objects.filter(pk=event.pk).update(is_free=True, created_at=timezone.now() + timedelta(minutes=1))
        response = self.client.get(reverse("core:home"))
        self.assertEqual(list(response.context["feed_free_events"]), [event])
        self.assertEqual(response.context["feed_new_events"][0].pk, event.pk)

    def test_accessibility_and_stroller_filters_are_independent(self):
        first, second = list(Event.objects.select_related("venue").order_by("pk")[:2])
        Venue.objects.update(accessible=False, stroller_access=False)
        Venue.objects.filter(pk=first.venue_id).update(accessible=True)
        Venue.objects.filter(pk=second.venue_id).update(stroller_access=True)
        for params, included, excluded in (({"accessible": "1"}, first, second), ({"stroller": "1"}, second, first)):
            response = self.client.get(reverse("catalog:event_list"), params)
            self.assertIn(included, response.context["events"])
            self.assertNotIn(excluded, response.context["events"])
        response = self.client.get(reverse("catalog:event_list"), {"accessible": "1", "stroller": "1"})
        self.assertFalse(response.context["events"].exists())

    def test_catalog_filters_by_age(self):
        response = self.client.get(reverse("catalog:event_list"), {"age": 4})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(all(event.age_from <= 4 <= event.age_to for event in response.context["events"]))

    def test_period_event_without_sessions_appears_only_for_dates_in_range(self):
        event = Event.objects.first()
        event.sessions.all().delete()
        start = timezone.localdate() + timedelta(days=2)
        end = start + timedelta(days=5)
        event.available_from = start
        event.available_until = end
        event.save(update_fields=("available_from", "available_until"))

        for day in (start, end):
            response = self.client.get(reverse("catalog:event_list"), {"date": day.isoformat()})
            self.assertIn(event, response.context["events"])
        response = self.client.get(reverse("catalog:event_list"), {"date": (end + timedelta(days=1)).isoformat()})
        self.assertNotIn(event, response.context["events"])
        detail = self.client.get(event.get_absolute_url())
        self.assertContains(detail, "Период посещения")
        self.assertContains(detail, "Дни и часы посещения уточняйте у организатора")

    def test_period_does_not_invent_dates_when_event_has_sessions(self):
        event = Event.objects.first()
        event.available_from = timezone.localdate()
        event.available_until = timezone.localdate() + timedelta(days=30)
        event.save(update_fields=("available_from", "available_until"))
        date_without_session = timezone.localdate() + timedelta(days=29)
        response = self.client.get(reverse("catalog:event_list"), {"date": date_without_session.isoformat()})
        self.assertNotIn(event, response.context["events"])

    def test_map_api_returns_coordinates(self):
        response = self.client.get(reverse("catalog:map_events_api"))
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertGreater(payload["count"], 0)
        self.assertIn("lat", payload["results"][0])

    def test_map_page_allows_origin_referrer_for_yandex_maps(self):
        response = self.client.get(reverse("catalog:event_map"))

        self.assertEqual(
            response.headers["Referrer-Policy"],
            "strict-origin-when-cross-origin",
        )

    def test_map_page_contains_route_and_walk_actions(self):
        response = self.client.get(reverse("catalog:event_map"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-map-sheet-route")
        self.assertContains(response, "data-map-sheet-walk")

    @override_settings(YANDEX_MAPS_API_KEY="")
    def test_guest_gets_login_and_catalog_without_a_map_api_key(self):
        response = self.client.get(reverse("catalog:event_map"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-map-enabled="false"')
        self.assertContains(response, 'data-points-module="')
        self.assertNotContains(response, 'data-point-form')
        self.assertNotContains(response, 'data-personal-sheet')
        self.assertContains(response, 'data-panel-open="points-login"', count=2)
        self.assertContains(response, 'data-map-list')
        self.assertContains(response, reverse("accounts:login") + "?next=%2Fevents%2Fmap%2F")
        self.assertContains(response, reverse("accounts:register"))
        self.assertNotContains(response, 'data-points-key-url')
        self.client.force_login(get_user_model().objects.create_user("test-reader"))
        response = self.client.get(reverse("catalog:event_map"))
        self.assertContains(response, 'data-point-form')
        self.assertContains(response, 'data-points-key-url')
        self.assertNotContains(response, 'data-panel-open="points-login"')
        self.assertContains(response, 'data-point-manual')
        self.assertContains(response, 'name="lat"')
        self.assertContains(response, 'name="lng"')
        self.assertContains(response, 'Точка сохранится только в этом браузере.')
        self.assertNotContains(response, 'api-maps.yandex.ru/v3/')

    @override_settings(YANDEX_MAPS_API_KEY="public-map-key")
    def test_personal_points_keep_the_public_map_and_catalog_actions(self):
        self.client.force_login(get_user_model().objects.create_user("test-reader"))
        response = self.client.get(reverse("catalog:event_map"), {"collection": "popular", "from": "collection"})

        self.assertContains(response, 'data-map-enabled="true"')
        self.assertContains(response, 'data-personal-route')
        self.assertContains(response, 'data-map-sheet-walk')
        self.assertContains(response, 'data-endpoint="/events/api/map/?collection=popular&amp;from=collection"')
        self.assertContains(response, 'href="/events/collections/popular/"')

    def test_walk_builder_page_is_available(self):
        response = self.client.get(reverse("catalog:walk_builder"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Маршрут на день")
        self.assertContains(response, 'data-walk-root')
        self.assertContains(response, 'data-limit="9"')
        self.assertContains(response, 'data-catalog-endpoint="/events/api/map/"')
        self.assertContains(response, 'data-walk-catalog-open')
        self.assertContains(response, 'data-panel-open="points-login"', count=2)
        self.assertNotContains(response, 'data-walk-points-dialog')
        self.assertNotContains(response, 'data-origin-personal-points')
        self.client.force_login(get_user_model().objects.create_user("test-reader"))
        response = self.client.get(reverse("catalog:walk_builder"))
        self.assertContains(response, 'data-walk-points-dialog')
        self.assertContains(response, 'data-origin-personal-points')
        self.assertContains(response, 'Выбрать из моих точек')

    def test_walk_api_preserves_selected_order_and_removes_duplicates(self):
        events = list(Event.objects.visible().order_by("pk")[:3])
        requested_ids = [
            events[2].pk,
            events[0].pk,
            events[2].pk,
            999999,
            "9" * 100,
        ]

        response = self.client.get(
            reverse("catalog:walk_events_api"),
            {"ids": ",".join(map(str, requested_ids))},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["limit"], 9)
        self.assertEqual(
            [event["id"] for event in payload["results"]],
            [events[2].pk, events[0].pk],
        )
        self.assertIn("lat", payload["results"][0])
        self.assertIn("lng", payload["results"][0])
        for field in ("date", "age", "price"):
            self.assertIn(field, payload["results"][0])

    def test_route_link_uses_unlocalized_coordinates(self):
        event = Event.objects.first()
        event.venue.location = Point(37.6176, 55.7558, srid=4326)
        event.venue.save(update_fields=("location",))

        response = self.client.get(event.get_absolute_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "https://yandex.ru/maps/?rtext=~55.7558%2C37.6176&amp;rtt=pd",
        )
        self.assertNotContains(response, "rtext=~55,7558,37,6176")
        self.assertContains(response, f'data-walk-button="{event.pk}"')

    def test_uploaded_cover_has_priority_over_legacy_url(self):
        event = Event.objects.first()
        EventImage.objects.create(event=event, image="events/test-cover.jpg", is_cover=True)

        self.assertEqual(event.display_cover_url, "/media/events/test-cover.jpg")

    def test_demo_covers_use_local_assets_on_home_and_detail(self):
        response = self.client.get(reverse("core:home"))
        self.assertNotContains(response, "https://images.unsplash.com/")
        for event in Event.objects.all():
            with self.subTest(event=event.slug):
                self.assertTrue(event.display_cover_url.startswith("/static/images/demo/"))
                self.assertContains(response, event.display_cover_url)
                detail = self.client.get(event.get_absolute_url())
                self.assertEqual(detail.context["gallery"][0]["url"], event.display_cover_url)
                self.assertNotContains(detail, "https://images.unsplash.com/")

    def test_all_demo_assets_are_valid_jpegs(self):
        for asset in DEMO_COVER_IMAGES.values():
            with self.subTest(asset=asset):
                path = finders.find(asset)
                self.assertIsNotNone(path)
                with Image.open(path) as image:
                    self.assertEqual(image.format, "JPEG")
                    image.verify()
                self.assertTrue(static(asset).startswith("/static/images/demo/"))

    def test_other_cover_urls_are_preserved(self):
        event = Event.objects.first()
        event.cover_url = "https://example.org/organizer-cover.jpg"
        self.assertEqual(event.display_cover_url, event.cover_url)

    def test_age_group_and_accessibility_filters_combine(self):
        events = list(Event.objects.visible().order_by("pk")[:3])
        for event, ages, accessible in zip(events, ((0, 3), (7, 10), (4, 7)), (True, True, False)):
            event.age_from, event.age_to = ages
            event.save(update_fields=("age_from", "age_to"))
            event.venue.accessible = accessible
            event.venue.save(update_fields=("accessible",))
        response = self.client.get(reverse("catalog:event_list"), {"age_group": "4-7", "accessible": "1"})
        results = list(response.context["events"])
        self.assertIn(events[1], results)
        self.assertNotIn(events[0], results)
        self.assertNotIn(events[2], results)

    def test_free_and_collection_filters(self):
        response = self.client.get(reverse("catalog:event_list"), {"free": "1", "collection": "recommended"})
        self.assertTrue(response.context["events"])
        self.assertTrue(all(event.is_free and event.is_recommended for event in response.context["events"]))

    def test_location_with_empty_radius_uses_default(self):
        events = list(Event.objects.visible().order_by("pk")[:2])
        for event, location in zip(events, (Point(37.62, 55.75), Point(30.32, 59.94))):
            event.venue.location = location
            event.venue.save(update_fields=("location",))
        response = self.client.get(reverse("catalog:event_list"), {"lat": "55.75", "lng": "37.62", "radius": ""})
        self.assertIn(events[0], response.context["events"])
        self.assertNotIn(events[1], response.context["events"])

    def test_invalid_filter_values_do_not_crash(self):
        response = self.client.get(reverse("catalog:event_list"), {"age": "²", "max_price": "9" * 100, "lat": "nan", "lng": "inf"})
        self.assertEqual(response.status_code, 200)

    def test_additional_filters_require_explicit_confirmed_values(self):
        events = list(Event.objects.select_related("venue").order_by("pk")[:3])
        for event, value in zip(events, (True, False, None)):
            Venue.objects.filter(pk=event.venue_id).update(has_children_room=value, has_cafe=value)
            Event.objects.filter(pk=event.pk).update(accepts_pushkin_card=value)
        for key in ("children_room", "cafe", "pushkin_card"):
            with self.subTest(filter=key):
                response = self.client.get(reverse("catalog:event_list"), {key: "1"})
                self.assertEqual(list(response.context["events"]), [events[0]])
                self.assertTrue(response.context["has_filters"])
                map_response = self.client.get(reverse("catalog:map_events_api"), {key: "1"})
                self.assertEqual([item["id"] for item in map_response.json()["results"]], [events[0].pk])

    def test_additional_filters_combine_with_category_and_age(self):
        events = list(Event.objects.select_related("venue").order_by("pk")[:2])
        for event in events:
            Venue.objects.filter(pk=event.venue_id).update(has_children_room=True, has_cafe=True)
            Event.objects.filter(pk=event.pk).update(accepts_pushkin_card=True, age_from=4, age_to=7)
        Event.objects.filter(pk=events[1].pk).update(accepts_pushkin_card=False, category_id=events[0].category_id)
        params = {"children_room": "1", "cafe": "1", "pushkin_card": "1", "age_group": "4-7", "category": events[0].category.slug}
        response = self.client.get(reverse("catalog:event_list"), params)
        self.assertEqual(list(response.context["events"]), [events[0]])
        for key, value in params.items():
            self.assertEqual(response.context["filters"][key], value)

    def test_new_catalog_flags_default_to_unknown(self):
        event = Event.objects.select_related("venue").first()
        self.assertIsNone(event.venue.has_children_room)
        self.assertIsNone(event.venue.has_cafe)
        self.assertIsNone(event.accepts_pushkin_card)

    def test_disabled_or_invalid_additional_filters_do_not_narrow_the_catalog(self):
        expected = list(self.client.get(reverse("catalog:event_list")).context["events"])
        for value in ("", "0", "true", "unexpected"):
            with self.subTest(value=value):
                response = self.client.get(reverse("catalog:event_list"), {key: value for key in ("children_room", "cafe", "pushkin_card")})
                self.assertEqual(list(response.context["events"]), expected)

    def test_detail_gallery_and_recommendations_use_published_data(self):
        event = Event.objects.first()
        EventImage.objects.create(event=event, image="events/second.jpg", sort_order=20)
        EventImage.objects.create(event=event, image="events/cover.jpg", is_cover=True)
        hidden = Event.objects.exclude(pk=event.pk).first()
        hidden.category = event.category
        hidden.venue = event.venue
        hidden.status = PublicationStatus.DRAFT
        hidden.save()

        response = self.client.get(event.get_absolute_url())
        self.assertEqual([image["url"] for image in response.context["gallery"]], ["/media/events/cover.jpg", "/media/events/second.jpg"])
        self.assertNotIn(hidden, response.context["related_events"])
        self.assertNotIn(hidden, response.context["venue_events"])

    def test_park_demo_details_have_three_distinct_recommendations(self):
        parks = Event.objects.visible().filter(category__slug="parks")
        self.assertEqual(parks.count(), 4)
        for event in parks:
            with self.subTest(event=event.slug):
                response = self.client.get(event.get_absolute_url())
                related = list(response.context["related_events"])
                self.assertEqual(len(related), 3)
                self.assertEqual(len({item.pk for item in related}), 3)
                self.assertNotIn(event, related)
                self.assertTrue(all(item.category_id == event.category_id for item in related))

    def test_guest_profile_links_existing_collections(self):
        response = self.client.get(reverse("core:profile"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("catalog:walk_builder"))
        self.assertContains(response, reverse("favorites:list"))
        self.assertNotContains(response, reverse("admin:catalog_event_add"))

    def test_favorites_cards_tolerate_malformed_ids(self):
        event = Event.objects.first()
        response = self.client.get(reverse("favorites:cards"), {"ids": f"{event.pk},²,{event.pk}," + "9" * 100})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["events"]), [event])


class DemoSeedTests(TestCase):
    def test_seed_can_be_repeated_without_duplicate_events_or_sessions(self):
        call_command("seed_demo", stdout=io.StringIO())
        events = {event.slug: event.pk for event in Event.objects.all()}
        sessions = set(Event.objects.values_list("sessions__pk", flat=True))
        self.assertEqual(len(events), 12)
        self.assertEqual(len(sessions), 12)
        self.assertNotIn(None, sessions)

        call_command("seed_demo", stdout=io.StringIO())

        self.assertEqual({event.slug: event.pk for event in Event.objects.all()}, events)
        self.assertEqual(set(Event.objects.values_list("sessions__pk", flat=True)), sessions)

    def test_dry_run_does_not_persist_demo_data(self):
        output = io.StringIO()
        call_command("seed_demo", dry_run=True, stdout=output)

        self.assertFalse(Event.objects.exists())
        self.assertFalse(Venue.objects.exists())
        self.assertFalse(Category.objects.exists())
        self.assertIn("created_events=12", output.getvalue())
        self.assertIn("rolled_back=yes", output.getvalue())


class VenueAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", verbosity=0)
        cls.user = get_user_model().objects.create_superuser(
            username="editor",
            email="editor@example.com",
            password="test-password",
        )

    @override_settings(YANDEX_MAPS_API_KEY="test-key")
    def test_change_page_contains_coordinate_picker(self):
        self.client.force_login(self.user)
        venue = Venue.objects.first()

        response = self.client.get(reverse("admin:catalog_venue_change", args=(venue.pk,)))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-venue-map')
        self.assertContains(response, 'data-map-enabled="true"')
        self.assertContains(response, "api-maps.yandex.ru/v3/")


class StageEventsCommandTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.source = Source.objects.create(name="Тестовая лента", parser_code="test-feed")
        Category.objects.create(name="Музеи", slug="museums")

    def test_dry_run_does_not_change_database(self):
        path = self._write_payload()
        output = io.StringIO()

        call_command("stage_events", path, source="test-feed", dry_run=True, stdout=output)

        self.assertEqual(ImportedEvent.objects.count(), 0)
        self.assertEqual(ImportRun.objects.count(), 0)
        self.assertIn("MODE=CHECK", output.getvalue())
        self.assertIn("rolled_back=yes", output.getvalue())

    def test_apply_stages_event_without_publishing(self):
        path = self._write_payload()
        output = io.StringIO()

        call_command("stage_events", path, source=str(self.source.pk), stdout=output)

        imported = ImportedEvent.objects.get()
        self.assertEqual(imported.title, "Научная ёлка")
        self.assertIsNone(imported.event)
        self.assertEqual(ImportRun.objects.get().staged_count, 1)
        self.assertIn("MODE=APPLY", output.getvalue())
        self.assertIn("rolled_back=no", output.getvalue())

    def test_repeat_import_preserves_editor_review_and_skipped_records(self):
        path = self._write_payload()
        call_command("stage_events", path, source="test-feed", stdout=io.StringIO())
        imported = ImportedEvent.objects.get()
        for status in (ImportedEventStatus.REVIEW, ImportedEventStatus.SKIPPED):
            imported.status = status
            imported.normalized_payload = {"price_from": 1050}
            imported.save(update_fields=["status", "normalized_payload"])
            output = io.StringIO()
            call_command("stage_events", path, source="test-feed", stdout=output)
            imported.refresh_from_db()
            self.assertEqual(imported.status, status)
            self.assertEqual(imported.normalized_payload, {"price_from": 1050})
            self.assertIn("PROTECTED=1", output.getvalue())

    def test_reviewed_import_can_create_prefilled_draft(self):
        path = self._write_payload()
        call_command("stage_events", path, source="test-feed", stdout=io.StringIO())

        imported = ImportedEvent.objects.get()
        event = promote_imported_event(imported)

        imported.refresh_from_db()
        self.assertEqual(imported.status, ImportedEventStatus.IMPORTED)
        self.assertEqual(event.status, PublicationStatus.DRAFT)
        self.assertEqual(event.venue.name, "Музей науки")
        self.assertFalse(event.venue.is_published)
        self.assertEqual(event.sessions.count(), 1)

    def test_period_import_creates_draft_without_invented_sessions(self):
        payload = [{
            "external_id": "exhibition-1",
            "title": "Выставка",
            "source_url": "https://example.com/exhibition/1",
            "venue_name": "Музей науки",
            "address": "Москва, Примерная улица, 1",
            "category": "museums",
            "age_from": 6,
            "available_from": "2026-10-06",
            "available_until": "2026-12-30",
        }]
        temporary = tempfile.NamedTemporaryFile(mode="w", suffix=".json", encoding="utf-8", delete=False)
        with temporary:
            json.dump(payload, temporary, ensure_ascii=False)
        self.addCleanup(Path(temporary.name).unlink, missing_ok=True)

        call_command("stage_events", temporary.name, source="test-feed", stdout=io.StringIO())
        imported = ImportedEvent.objects.get()
        self.assertEqual(imported.normalized_payload["available_until"], "2026-12-30")
        event = promote_imported_event(imported)
        self.assertEqual(event.status, PublicationStatus.DRAFT)
        self.assertEqual(event.sessions.count(), 0)
        self.assertEqual(event.available_until.isoformat(), "2026-12-30")

    def test_promotion_blocks_duplicate_venue_with_differently_written_address(self):
        Venue.objects.create(name="Музей науки", slug="existing-museum", address="Москва, Примерная ул., 1")
        path = self._write_payload()
        call_command("stage_events", path, source="test-feed", stdout=io.StringIO())
        with self.assertRaises(ImportPromotionError):
            promote_imported_event(ImportedEvent.objects.get())
        self.assertEqual(Venue.objects.count(), 1)
        self.assertEqual(Event.objects.count(), 0)

    def _write_payload(self):
        payload = [
            {
                "external_id": "event-42",
                "title": "Научная ёлка",
                "source_url": "https://example.com/events/42",
                "venue_name": "Музей науки",
                "address": "Москва, Примерная улица, 1",
                "category": "museums",
                "organizer": "Музей науки",
                "age_from": 6,
                "age_to": 12,
                "sessions": [{"starts_at": "2026-12-20T12:00:00+03:00"}],
            }
        ]
        temporary = tempfile.NamedTemporaryFile(mode="w", suffix=".json", encoding="utf-8", delete=False)
        with temporary:
            json.dump(payload, temporary, ensure_ascii=False)
        self.addCleanup(Path(temporary.name).unlink, missing_ok=True)
        return temporary.name
