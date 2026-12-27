"""Choose three different stops with a bound on every pair, including the endpoints."""
from itertools import combinations, permutations
from math import asin, cos, radians, sin, sqrt
from random import shuffle

from django.contrib.gis.db.models.functions import Distance
from django.contrib.gis.measure import D
from django.db.models import Exists, OuterRef, Q, Subquery
from django.utils import timezone

from ..models import Event, EventSession, Venue
from ..opening import matching_ids

MAX_GAP_M = 2000
ORIGIN_RADIUS_KM = 5


def distance(a, b):
    lat1, lat2 = radians(a[1]), radians(b[1])
    half = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin(radians(b[0] - a[0]) / 2) ** 2
    return 12_742_000 * asin(sqrt(min(1, half)))


def nearby_triple(stops, origin=None):
    """Every valid cluster in the search area has a chance to be selected."""
    candidates = list(stops)
    if origin is not None:
        candidates = [p for p in candidates if distance(origin, p[1]) > 1]
    shuffle(candidates)

    for anchor in candidates:
        neighbors = [p for p in candidates if 1 < distance(anchor[1], p[1]) <= MAX_GAP_M]
        shuffle(neighbors)
        for left, right in combinations(neighbors, 2):
            if not 1 < distance(left[1], right[1]) <= MAX_GAP_M:
                continue

            def length(order):
                a, b, c = (point for _, point in order)
                return (distance(origin, a) if origin else 0) + distance(a, b) + distance(b, c)

            route = min(permutations((anchor, left, right)), key=length)
            return [event_id for event_id, _ in route]
    return []


def random_walk_ids(center=None):
    venues = Venue.objects.filter(is_published=True, location__isnull=False)
    if center is not None:
        venues = venues.filter(location__distance_lte=(center, D(km=ORIGIN_RADIUS_KM)))
    now = timezone.localtime()
    events = Event.objects.visible()
    visits = matching_ids(events.filter(venue__in=venues), now.date(), now.date(), now.hour * 60 + now.minute)
    sessions = EventSession.objects.filter(event_id=OuterRef("pk"))
    at_venue = (
        events.filter(Q(is_ongoing=False) | Q(pk__in=visits), venue_id=OuterRef("pk"))
        .filter(~Exists(sessions) | Exists(sessions.filter(starts_at__gte=now)))
        .order_by("-is_featured", "title", "pk")
    )
    candidates = (
        venues.annotate(event_id=Subquery(at_venue.values("pk")[:1]))
        .filter(event_id__isnull=False)
        .order_by(Distance("location", center) if center is not None else "name", "pk")
        .values_list("event_id", "location")[:500]
    )
    return nearby_triple(((pk, point.coords) for pk, point in candidates), center.coords if center else None)
