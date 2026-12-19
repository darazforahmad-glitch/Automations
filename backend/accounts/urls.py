from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register("accounts", views.SocialAccountViewSet, basename="socialaccount")

urlpatterns = [
    path("", include(router.urls)),
    path("accounts/<str:platform>/connect/", views.connect, name="account-connect"),
    path("accounts/<str:platform>/callback/", views.callback, name="account-callback"),
    path("schedule-preference/", views.SchedulePreferenceView.as_view(), name="schedule-preference"),
]
