from django.contrib import admin
from django.urls import include, path
from imports_app.views import (
    AuthMeView,
    DashboardView,
    GoogleCallbackView,
    GoogleLoginView,
    GoogleLogoutView,
)

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/dashboard/", DashboardView.as_view(), name="dashboard"),
    path("api/auth/google/login/", GoogleLoginView.as_view(), name="google-login"),
    path(
        "api/auth/google/callback/",
        GoogleCallbackView.as_view(),
        name="google-callback",
    ),
    path("api/auth/me/", AuthMeView.as_view(), name="auth-me"),
    path("api/auth/logout/", GoogleLogoutView.as_view(), name="google-logout"),
    path("api/", include("imports_app.urls")),
]
