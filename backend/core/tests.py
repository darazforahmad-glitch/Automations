"""Smoke tests for the request path under the production configuration.

CI runs the suite with DEBUG off so it exercises the real settings. That once
meant SECURE_SSL_REDIRECT turned every request from the test client into a 301
and the whole API suite failed on a configuration detail. These tests fail
loudly if anything reintroduces a blanket redirect or otherwise breaks the
plain-HTTP request path.
"""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

User = get_user_model()


class HealthEndpointTests(TestCase):
    def test_health_is_reachable_over_plain_http(self):
        response = self.client.get(reverse("health"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()["status"], "ok")

    def test_health_needs_no_authentication(self):
        """It is a container healthcheck — it must work without credentials."""
        response = self.client.get(reverse("health"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)


class RequestPathTests(APITestCase):
    """Every status below must be the view's own, never a 301 from middleware."""

    def setUp(self):
        self.user = User.objects.create_user("ahmad", password="test-pass-123")

    def test_unauthenticated_api_request_is_401_not_a_redirect(self):
        response = self.client.get(reverse("post-list"))
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_authenticated_api_request_is_200_not_a_redirect(self):
        self.client.force_authenticate(self.user)
        response = self.client.get(reverse("post-list"))
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_token_endpoint_issues_a_pair(self):
        response = self.client.post(
            reverse("token_obtain_pair"),
            {"username": "ahmad", "password": "test-pass-123"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("access", response.data)
        self.assertIn("refresh", response.data)

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_redirect_middleware_still_works_when_deliberately_enabled(self):
        """Guards the guard: TESTING must not disable the feature outright."""
        response = self.client.get(reverse("post-list"))
        self.assertEqual(response.status_code, status.HTTP_301_MOVED_PERMANENTLY)
        self.assertTrue(response["Location"].startswith("https://"))
