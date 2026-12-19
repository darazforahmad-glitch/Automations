from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpResponseRedirect
from django.shortcuts import redirect
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import api_view, permission_classes
from rest_framework.generics import RetrieveUpdateAPIView
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response

from core.enums import Platform

from .models import SchedulePreference, SocialAccount
from .oauth import OAuthError
from .serializers import SchedulePreferenceSerializer, SocialAccountSerializer
from .services import complete_connect, pop_state, start_connect


class SocialAccountViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """Connected accounts. Created through the OAuth callback, not by POST."""

    serializer_class = SocialAccountSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return SocialAccount.objects.filter(user=self.request.user)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def connect(request, platform: str):
    """Hand the frontend a provider authorize URL to redirect the user to."""
    if platform not in Platform.values:
        return Response(
            {"detail": f"Unknown platform '{platform}'."},
            status=status.HTTP_400_BAD_REQUEST,
        )
    try:
        authorize_url = start_connect(platform, request.user.id)
    except OAuthError as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    return Response({"authorize_url": authorize_url})


@api_view(["GET"])
@permission_classes([AllowAny])
def callback(request, platform: str):
    """OAuth redirect target.

    The browser arrives here without an Authorization header, so the signed
    one-shot ``state`` value is what authenticates the request — it is the only
    thing tying this callback back to the user who started the flow.
    """

    def back_to_frontend(**params) -> HttpResponseRedirect:
        base = settings.FRONTEND_BASE_URL.rstrip("/")
        return redirect(f"{base}/accounts?{urlencode(params)}")

    if error := request.GET.get("error"):
        description = request.GET.get("error_description", error)
        return back_to_frontend(connected=platform, status="denied", detail=description)

    code = request.GET.get("code")
    state = request.GET.get("state")
    if not code or not state:
        return back_to_frontend(
            connected=platform, status="error", detail="Missing code or state"
        )

    try:
        payload = pop_state(state)
        if payload.get("platform") != platform:
            raise OAuthError("State does not match this platform")
        account = complete_connect(platform, code, payload)
    except OAuthError as exc:
        return back_to_frontend(connected=platform, status="error", detail=str(exc))
    except Exception as exc:  # noqa: BLE001 - never leave the user on a 500 page
        return back_to_frontend(connected=platform, status="error", detail=str(exc)[:200])

    return back_to_frontend(
        connected=platform, status="ok", handle=account.handle or account.display_name
    )


class SchedulePreferenceView(RetrieveUpdateAPIView):
    """The user's timezone and preferred daily posting slots."""

    serializer_class = SchedulePreferenceSerializer
    permission_classes = [IsAuthenticated]

    def get_object(self):
        preference, _ = SchedulePreference.objects.get_or_create(user=self.request.user)
        return preference
