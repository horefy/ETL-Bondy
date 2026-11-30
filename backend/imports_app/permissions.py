from rest_framework.permissions import BasePermission, SAFE_METHODS


def get_user_role(request):
    if request.user.is_superuser or request.user.is_staff:
        return "ADMIN"
    from .domain_models import PortalUser

    profile = PortalUser.objects.filter(email__iexact=request.user.email).first()
    role = profile.role if profile else request.session.get("bondy_portal_role", "LECTEUR")
    return {
        "LECTEUR": "VIEWER",
        "VALIDATEUR": "VALIDATOR",
        "OPERATEUR": "OPERATOR",
    }.get(role, role)


class RolePermission(BasePermission):
    message = (
        "Votre rôle est en lecture seule. Demandez à un administrateur "
        "de vous attribuer le rôle Opérateur ou Validateur pour lancer une collecte."
    )

    role_by_method = {
        "POST": {"ADMIN", "OPERATOR", "VALIDATOR"},
        "PUT": {"ADMIN", "OPERATOR", "VALIDATOR"},
        "PATCH": {"ADMIN", "OPERATOR", "VALIDATOR"},
        "DELETE": {"ADMIN"},
    }

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        role = get_user_role(request)
        if request.method in SAFE_METHODS:
            return True
        return role in self.role_by_method.get(request.method, set())
