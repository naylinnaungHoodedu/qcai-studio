import logging
import mimetypes
from pathlib import Path
from typing import Iterator

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.core.auth import AuthUser, get_current_user
from app.core.corpus_governance import get_corpus_registry
from app.core.config import ALL_VIDEO_NAMES, SOURCE_DOCUMENT_NAMES, SOURCE_VIDEO_NAMES, Settings, get_settings
from app.core.data_planes import PrivatePlaneAccessError, assert_public_plane_path
from app.core.db import get_db
from app.core.guest_tokens import GUEST_TOKEN_COOKIE
from app.services.local_accounts import AUTH_SESSION_COOKIE_NAME
from app.core.source_assets import source_asset_lookup_ids
from app.core.structured_logging import FIELDS
from app.services.security_log import record_security_event, route_template

router = APIRouter(prefix="/source-assets", tags=["source-assets"])
VIDEO_OPEN_ENDED_RANGE_CHUNK_SIZE = 8 * 1024 * 1024
LOGGER = logging.getLogger("qcai.api.assets")
MEDIA_TYPE_OVERRIDES = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def _require_asset_access(
    request: Request,
    authorization: str | None = Header(default=None),
    x_demo_user: str | None = Header(default=None),
    x_demo_role: str | None = Header(default=None),
    qcai_session_token: str | None = Cookie(default=None, alias=AUTH_SESSION_COOKIE_NAME),
    qcai_guest_token: str | None = Cookie(default=None, alias=GUEST_TOKEN_COOKIE),
    settings: Settings = Depends(get_settings),
    # Closed when the route returns, before the file is sent: a download never holds a database connection (LIVE-01).
    db: Session = Depends(get_db, scope="function"),
) -> AuthUser:
    if not authorization and not x_demo_user and not x_demo_role and not qcai_session_token and not qcai_guest_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required for source assets.")
    user = get_current_user(
        request=request,
        authorization=authorization,
        x_demo_user=x_demo_user,
        x_demo_role=x_demo_role,
        qcai_session_token=qcai_session_token,
        qcai_guest_token=qcai_guest_token,
        settings=settings,
        db=db,
    )
    if user.role not in {"learner", "admin"}:
        record_security_event(
            "authz.denied",
            "denied",
            connection=request,
            actor_role=user.role,
            subject=user.user_id,
            details={"route": route_template(request), "required": "role:admin|learner", "provider": user.provider},
        )
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient role for source assets.")
    return user


def _public_plane(path: Path, settings: Settings) -> Path:
    # No API path to the private plane (task 2.8): a resolved path under a private-plane glob, or a licensed
    # volume, is the same 404 as a missing file, whatever the root resolves to.
    try:
        assert_public_plane_path(path, settings.project_root)
    except PrivatePlaneAccessError:
        raise HTTPException(status_code=404, detail="Source asset not found.") from None
    return path


# A resolved asset: the file to read, its logical filename (which gives the media type: a content-addressed object has
# no extension) and, under ASSET_SOURCE=mount, the manifest size the file must still have (None under checkout).
ResolvedAsset = tuple[Path, str, int | None]


def _resolve_from_media_store(name: str, settings: Settings) -> ResolvedAsset:
    """ASSET_SOURCE=mount (V-1, P2-12-D-15): an approved, present video from the media store; SOURCE_ASSETS_ROOT is never
    consulted. An unapproved item (V06 included) is the same 404 as under checkout; a missing object is "not found".
    MEDIA_VERIFY=sha256 (PD-114): an object not yet hashed is 503 with Retry-After, and a mismatched one is "not found"
    (SC-11D-11); under size the store answers "present" and this is V-1's path."""
    from app.core.media_store import MISMATCHED, UNVERIFIED, get_media_store

    get_corpus_registry(settings).require_public_asset(name)
    store = get_media_store(settings)
    media, state = store.serve_state(name)
    if media is None or state == MISMATCHED:
        raise HTTPException(status_code=404, detail="Source asset not found.")
    if state == UNVERIFIED:
        raise HTTPException(status_code=503, detail="Source asset is being verified.", headers={"Retry-After": "30"})
    try:
        assert_public_plane_path(media.path, store.root)
    except PrivatePlaneAccessError:
        raise HTTPException(status_code=404, detail="Source asset not found.") from None
    return media.path, name, media.size_bytes


def _known_name(matches, settings: Settings) -> str:
    """The known asset name a mount lookup refers to. A legacy id is built from the stem only, so a document and the video
    of the same stem share it (eight approved videos do): the first match the registry may serve (is_servable_asset:
    approved and bound) wins, so an approved video is reached by its legacy id under mount as it is under checkout
    (V1-R1-01). Without a servable match the first match is kept, and require_public_asset answers it with the usual "not
    approved" 404."""
    names = [name for name in [*SOURCE_DOCUMENT_NAMES, *ALL_VIDEO_NAMES] if matches(name)]
    if not names:
        raise HTTPException(status_code=404, detail="Source asset not found.")
    registry = get_corpus_registry(settings)
    return next((name for name in names if registry.is_servable_asset(name)), names[0])


def _resolve_from_checkout(names: list[str], settings: Settings) -> ResolvedAsset:
    """ASSET_SOURCE=checkout: governance before the filesystem (design E13, PD-105). The names the request matches, documents
    first (the order of SOURCE_DOCUMENT_NAMES then SOURCE_VIDEO_NAMES); those the registry may not serve are dropped before
    any file is looked at, and the first remaining one present on disk is served. No servable match is the "not approved"
    404, whether or not a file exists; a servable match with no file is "not found". So an unbound item (the 2026 video) is
    404 with enforcement on or off, and a legacy id shared by an approved video and an unapproved same-stem document
    reaches the video under enforcement as it does under mount."""
    if not names:
        raise HTTPException(status_code=404, detail="Source asset not found.")
    registry = get_corpus_registry(settings)
    servable = [name for name in names if registry.is_servable_asset(name)]
    if not servable:
        registry.require_public_asset(names[0])  # raises the "not approved" 404
    for name in servable:
        for path in settings._resolve_source_assets([name]):
            return _public_plane(path, settings), path.name, None
    raise HTTPException(status_code=404, detail="Source asset not found.")


def _resolve_asset_path(filename: str) -> ResolvedAsset:
    settings = get_settings()
    if settings.asset_source == "mount":
        return _resolve_from_media_store(_known_name(lambda name: name == filename, settings), settings)
    # An unknown name keeps today's answer: governance first ("not approved" when enforcement refuses it), then "not found".
    get_corpus_registry(settings).require_public_asset(filename)
    return _resolve_from_checkout([name for name in [*SOURCE_DOCUMENT_NAMES, *SOURCE_VIDEO_NAMES] if name == filename], settings)


def _resolve_asset_path_by_id(asset_id: str) -> ResolvedAsset:
    settings = get_settings()
    if settings.asset_source == "mount":
        return _resolve_from_media_store(_known_name(lambda name: asset_id in source_asset_lookup_ids(name), settings), settings)
    return _resolve_from_checkout([name for name in [*SOURCE_DOCUMENT_NAMES, *SOURCE_VIDEO_NAMES] if asset_id in source_asset_lookup_ids(name)], settings)


def _iter_file_range(path: Path, start: int, end: int, chunk_size: int = 1024 * 1024) -> Iterator[bytes]:
    with path.open("rb") as stream:
        stream.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            data = stream.read(min(chunk_size, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


class _IgnoredRange(Exception):
    """A Range header the server ignores (RFC 9110 14.2): an unknown unit, or several ranges, which this server does not
    serve as multipart. The full representation is sent with 200 instead (V1-R1-02)."""


def _not_satisfiable(file_size: int, detail: str) -> HTTPException:
    # RFC 9110 15.5.17: a 416 carries the current length of the representation.
    return HTTPException(status_code=416, detail=detail, headers={"Content-Range": f"bytes */{file_size}"})


def _parse_range(range_header: str, file_size: int) -> tuple[int, int]:
    """One satisfiable byte range of the representation. Raises _IgnoredRange for a header to ignore (an unknown unit or
    a multi-range request) and a 416 with Content-Range: bytes */<size> for a range that cannot be satisfied."""
    unit, separator, raw_range = range_header.strip().partition("=")
    if not separator or unit.strip().lower() != "bytes":
        raise _IgnoredRange
    raw_range = raw_range.strip()
    if "," in raw_range:
        raise _IgnoredRange
    start_text, _, end_text = raw_range.partition("-")
    start_text, end_text = start_text.strip(), end_text.strip()

    if not start_text and not end_text:
        raise _not_satisfiable(file_size, "Invalid byte range.")

    try:
        if start_text:
            start = int(start_text)
            end = int(end_text) if end_text else file_size - 1
        else:
            suffix_length = int(end_text)
            if suffix_length <= 0:
                raise _not_satisfiable(file_size, "Invalid suffix byte range.")
            start = max(file_size - suffix_length, 0)
            end = file_size - 1
    except ValueError as exc:
        raise _not_satisfiable(file_size, "Invalid byte range.") from exc

    if start < 0 or start >= file_size or end < start:
        raise _not_satisfiable(file_size, "Requested range is not satisfiable.")

    return start, min(end, file_size - 1)


def _is_open_ended_byte_range(range_header: str) -> bool:
    unit, separator, raw_range = range_header.strip().partition("=")
    if not separator or unit.strip().lower() != "bytes":
        return False
    raw_range = raw_range.strip()
    if "," in raw_range:
        return False
    start_text, _, end_text = raw_range.partition("-")
    return bool(start_text.strip()) and not end_text.strip()


def _resolve_media_type(path: Path) -> str:
    return MEDIA_TYPE_OVERRIDES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _serve_source_asset(
    resolved: ResolvedAsset,
    request: Request,
) -> Response:
    path, media_name, expected_size = resolved
    try:
        file_size = path.stat().st_size
    except OSError:
        LOGGER.warning("Source asset temporarily unavailable", exc_info=True, extra={FIELDS: {"event": "assets.source_unavailable"}})
        raise HTTPException(status_code=503, detail="Source asset temporarily unavailable.")
    if expected_size is not None and file_size != expected_size:
        # V-1: a media object rewritten after start-up is not the approved bytes; it is not served (start-up refuses it).
        from app.core.source_assets import source_asset_id

        LOGGER.warning("Media object size changed", extra={FIELDS: {"event": "assets.media_size_changed", "item_id": source_asset_id(media_name)}})
        raise HTTPException(status_code=503, detail="Source asset temporarily unavailable.")
    # The logical filename gives the type: a content-addressed object has no extension.
    media_type = _resolve_media_type(Path(media_name))
    headers = {"Accept-Ranges": "bytes", "Content-Length": str(file_size)}
    range_header = request.headers.get("range")
    byte_range: tuple[int, int] | None = None
    if range_header:
        try:
            byte_range = _parse_range(range_header, file_size)
        except _IgnoredRange:
            byte_range = None

    if byte_range is not None:
        start, end = byte_range
        if media_type.startswith("video/") and _is_open_ended_byte_range(range_header):
            end = min(start + VIDEO_OPEN_ENDED_RANGE_CHUNK_SIZE - 1, file_size - 1)
        content_length = end - start + 1
        headers.update(
            {
                "Content-Range": f"bytes {start}-{end}/{file_size}",
                "Content-Length": str(content_length),
            }
        )
        if request.method == "HEAD":
            return Response(status_code=206, media_type=media_type, headers=headers)
        return StreamingResponse(
            _iter_file_range(path, start, end),
            status_code=206,
            media_type=media_type,
            headers=headers,
        )

    if request.method == "HEAD":
        return Response(status_code=200, media_type=media_type, headers=headers)

    if media_type.startswith("video/") or range_header:
        # Large video assets need chunked streaming on Cloud Run; eager file responses
        # can fail on full-body GETs even when ranged delivery is healthy. A Range header this server ignored is
        # never handed to FileResponse, which would parse it again and answer 400 or multipart.
        return StreamingResponse(
            _iter_file_range(path, 0, file_size - 1),
            status_code=200,
            media_type=media_type,
            headers={"Accept-Ranges": "bytes"},
        )

    return FileResponse(path, media_type=media_type, headers=headers)


@router.api_route("/by-id/{asset_id}", methods=["GET", "HEAD"])
def get_source_asset_by_id(
    asset_id: str,
    request: Request,
    _: AuthUser = Depends(_require_asset_access),
):
    return _serve_source_asset(_resolve_asset_path_by_id(asset_id), request)


@router.api_route("/{filename}", methods=["GET", "HEAD"])
def get_source_asset(
    filename: str,
    request: Request,
    _: AuthUser = Depends(_require_asset_access),
):
    return _serve_source_asset(_resolve_asset_path(filename), request)
