from spiderweb.exceptions import NotFound
from spiderweb.response import FileResponse, JsonResponse
from spiderweb.utils import resolve_within_root


def http403(request):
    return JsonResponse(data={"error": "Forbidden"}, status_code=403)


def http404(request):
    return JsonResponse(
        data={"error": f"Route `{request.path}` not found"}, status_code=404
    )


def http405(request):
    return JsonResponse(data={"error": "Method not allowed"}, status_code=405)


def http500(request):
    return JsonResponse(data={"error": "Internal server error"}, status_code=500)


def send_file(request, filename: str) -> FileResponse:
    for folder in request.server.staticfiles_dirs:
        requested_path = resolve_within_root(request.server.BASE_DIR / folder, filename)
        if requested_path is not None and requested_path.is_file():
            return FileResponse(filename=requested_path)
    raise NotFound


def send_media_file(request, filename: str) -> FileResponse:
    requested_path = resolve_within_root(
        request.server.BASE_DIR / request.server.media_dir, filename
    )
    if requested_path is not None and requested_path.is_file():
        return FileResponse(filename=requested_path)
    raise NotFound
