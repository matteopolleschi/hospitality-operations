from rest_framework.permissions import BasePermission

from .actor import resolve_actor


class ActionRolePermission(BasePermission):
    """Deny by default: an action is allowed only if listed in ``view.action_roles``."""

    message = "Your role is not allowed to perform this action."

    def has_permission(self, request, view):
        actor = resolve_actor(request)
        allowed = getattr(view, "action_roles", {}).get(getattr(view, "action", None))
        if not allowed:
            return False
        return actor.has(*allowed)
