from django.urls import path

from . import views
from . import routing_views

app_name = "catalog"

urlpatterns = [
    path("", views.event_list, name="event_list"),
    path("about/photos/", views.photo_credits, name="photo_credits"),
    path("map/", views.event_map, name="event_map"),
    path("collections/nearby/", views.event_collection, {"collection": "nearby"}, name="nearby"),
    path("collections/popular/", views.event_collection, {"collection": "popular"}, name="popular"),
    path("walk/", views.walk_builder, name="walk_builder"),
    path("walks/", views.saved_walks, name="saved_walks"),
    path("api/map/", views.map_events_api, name="map_events_api"),
    path("api/walk/", views.walk_events_api, name="walk_events_api"),
    path("api/walk/points-key/", routing_views.personal_points_key, name="personal_points_key"),
    path("api/walk/random/", routing_views.walk_random, name="walk_random"),
    path("api/walk/times/", routing_views.walk_route_times, name="walk_route_times"),
    path("api/walk/geocode/", routing_views.walk_geocode, name="walk_geocode"),
    path("<slug:slug>/calendar.ics", views.event_calendar, name="event_calendar"),
    path("<slug:slug>/", views.event_detail, name="event_detail"),
]
