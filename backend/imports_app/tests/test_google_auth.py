import json
import os
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from imports_app.domain_models import GoogleAccount, PortalUser


class OAuthResponse:
    def __init__(self, value):
        self.payload = json.dumps(value).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self):
        return self.payload


class GoogleOAuthTests(TestCase):
    env = {
        "GOOGLE_CLIENT_ID": "test-client-id",
        "GOOGLE_CLIENT_SECRET": "test-client-secret",
        "GOOGLE_REDIRECT_URI": "http://127.0.0.1:8000/api/auth/google/callback/",
        "FRONTEND_PUBLIC_URL": "http://127.0.0.1:5173",
    }

    @patch.dict(os.environ, env)
    def test_login_redirect_requests_google_workspace_identity(self):
        response = self.client.get("/api/auth/google/login/")

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("https://accounts.google.com/o/oauth2/v2/auth?"))
        self.assertIn("hd=bondy.earth", response["Location"])
        self.assertIn("openid+email+profile", response["Location"])
        self.assertTrue(self.client.session.get("google_oauth_state"))

    @patch.dict(os.environ, env)
    def test_link_flow_requests_fresh_google_consent_for_the_signed_in_user(self):
        user = User.objects.create_user(
            username="operator@bondy.earth",
            email="operator@bondy.earth",
        )
        self.client.force_login(user)
        session = self.client.session
        session["bondy_portal_role"] = "VALIDATEUR"
        session.save()
        authenticated_session_key = self.client.session.session_key

        response = self.client.get("/api/auth/google/login/?link=1")

        query = parse_qs(urlparse(response["Location"]).query)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(query["prompt"], ["consent select_account"])
        self.assertEqual(
            self.client.session["google_oauth_link_email"],
            "operator@bondy.earth",
        )
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertNotEqual(self.client.session.session_key, authenticated_session_key)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 403)

    @patch.dict(os.environ, env)
    def test_cancelled_reauthorization_clears_the_temporary_oauth_session(self):
        user = User.objects.create_user(
            username="operator@bondy.earth",
            email="operator@bondy.earth",
        )
        self.client.force_login(user)
        self.client.get("/api/auth/google/login/?link=1")

        response = self.client.get("/api/auth/google/callback/?error=access_denied")

        self.assertEqual(response.status_code, 302)
        self.assertIn("auth_error=", response["Location"])
        self.assertIn("sessionid", response.cookies)
        self.assertEqual(response.cookies["sessionid"]["max-age"], 0)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 403)
        self.assertNotIn("google_oauth_state", self.client.session)

    def test_logout_endpoint_flushes_the_server_session_and_clears_auth_cookies(self):
        user = User.objects.create_user(
            username="operator@bondy.earth",
            email="operator@bondy.earth",
        )
        self.client.force_login(user)
        self.client.session["bondy_portal_role"] = "OPERATEUR"
        self.client.session.save()

        response = self.client.get("/api/auth/logout/")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "http://127.0.0.1:5173/")
        self.assertEqual(response.cookies["sessionid"]["max-age"], 0)
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 403)

    @patch.dict(os.environ, env)
    @patch("imports_app.views.request_module.urlopen")
    def test_callback_creates_bondy_user_and_session(self, urlopen):
        urlopen.side_effect = [
            OAuthResponse({"access_token": "test-access-token"}),
            OAuthResponse({
                "sub": "google-user-123",
                "email": "employee@bondy.earth",
                "email_verified": True,
                "given_name": "Bondy",
                "family_name": "Employee",
            }),
        ]
        self.client.get("/api/auth/google/login/")
        state = self.client.session["google_oauth_state"]

        response = self.client.get("/api/auth/google/callback/", {"code": "test-code", "state": state})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "http://127.0.0.1:5173/")
        self.assertTrue(User.objects.filter(username="employee@bondy.earth").exists())
        self.assertTrue(PortalUser.objects.filter(email="employee@bondy.earth", role="LECTEUR").exists())
        self.assertTrue(GoogleAccount.objects.filter(google_user_id="google-user-123").exists())
        self.assertEqual(self.client.session["bondy_portal_role"], "LECTEUR")
        self.assertEqual(self.client.get("/api/auth/me/").status_code, 200)

    @patch.dict(os.environ, env)
    @patch("imports_app.views.request_module.urlopen")
    def test_callback_rejects_unverified_or_external_domain(self, urlopen):
        urlopen.side_effect = [
            OAuthResponse({"access_token": "test-access-token"}),
            OAuthResponse({
                "sub": "external-user",
                "email": "employee@example.com",
                "email_verified": True,
            }),
        ]
        self.client.get("/api/auth/google/login/")
        state = self.client.session["google_oauth_state"]

        response = self.client.get("/api/auth/google/callback/", {"code": "test-code", "state": state})

        self.assertEqual(response.status_code, 302)
        self.assertIn("auth_error=", response["Location"])
        self.assertFalse(User.objects.exists())
