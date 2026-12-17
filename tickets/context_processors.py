from .permissions import is_technician


def roles(request):
    user = getattr(request, "user", None)
    return {"is_technician": bool(user and user.is_authenticated and is_technician(user))}
