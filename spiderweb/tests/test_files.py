import os
import string
from io import BytesIO
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from spiderweb.files import MediaFile, _sanitize_filename
from spiderweb.response import HttpResponse
from spiderweb.tests.helpers import setup


class FakeMultipartPart:
    def __init__(
        self,
        *,
        filename: str,
        content_type: str,
        data: bytes,
        name: str,
        charset: str | None,
        headerlist: list[tuple[str, str]],
        memfile_limit: int,
        buffer_size: int,
    ):
        self.filename = filename
        self.content_type = content_type
        self.file = BytesIO(data)
        self.size = len(data)
        self.name = name
        self.charset = charset
        self.headerlist = headerlist
        self.memfile_limit = memfile_limit
        self.buffer_size = buffer_size

    def save_as(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            f.write(self.file.getvalue())


class FakeServer:
    def __init__(self, base_dir: Path, media_dir: Path | str):
        self.BASE_DIR = base_dir
        self.media_dir = media_dir


# Strategies
safe_stem = st.text(
    alphabet=string.ascii_letters + string.digits + "_-",
    min_size=1,
    max_size=12,
)
safe_ext = st.text(alphabet=string.ascii_lowercase, min_size=1, max_size=4).map(
    lambda s: "." + s
)
filenames = st.builds(lambda stem, ext: stem + ext, safe_stem, safe_ext)
content_types = st.sampled_from(["application/octet-stream", "text/plain", "image/png"])
part_names = st.text(
    alphabet=string.ascii_letters + string.digits + "_-", min_size=1, max_size=20
)
charsets = st.one_of(st.none(), st.sampled_from(["utf-8", "latin-1"]))
header_pairs = st.tuples(
    st.text(alphabet=string.ascii_letters + "-", min_size=1, max_size=12),
    st.text(alphabet=string.printable, min_size=0, max_size=20),
)
headerlists = st.lists(header_pairs, max_size=3)
mem_limits = st.integers(min_value=1024, max_value=1024 * 1024)
buf_sizes = st.integers(min_value=1, max_value=64 * 1024)


@given(
    filename=filenames,
    content_type=content_types,
    data=st.binary(max_size=512),
    name=part_names,
    charset=charsets,
    headerlist=headerlists,
    memfile_limit=mem_limits,
    buffer_size=buf_sizes,
)
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_mediafile_attribute_passthrough_and_read_seek(
    tmp_path,
    filename,
    content_type,
    data,
    name,
    charset,
    headerlist,
    memfile_limit,
    buffer_size,
):
    media_dir = tmp_path / "media"
    media_dir.mkdir(exist_ok=True)
    server = FakeServer(tmp_path, media_dir.relative_to(tmp_path))

    part = FakeMultipartPart(
        filename=filename,
        content_type=content_type,
        data=data,
        name=name,
        charset=charset,
        headerlist=headerlist,
        memfile_limit=memfile_limit,
        buffer_size=buffer_size,
    )

    mf = MediaFile(server, part)

    # Attribute passthrough
    assert mf.filename == filename
    assert mf.content_type == content_type
    assert mf.size == len(data)
    assert mf.name == name
    assert mf.charset == charset
    assert mf.headerlist == headerlist
    assert mf.memfile_limit == memfile_limit
    assert mf.buffer_size == buffer_size

    # read/seek delegate to underlying file
    assert mf.read() == data
    assert mf.seek(0) == 0
    assert mf.read() == data

    # Save without existing collision (ensure clean path per example)
    dest = tmp_path / server.media_dir / filename
    if dest.exists():
        dest.unlink()
    saved_path = mf.save()
    assert saved_path == dest
    assert saved_path.exists()
    assert saved_path.read_bytes() == data


@given(
    filename=filenames,
    data=st.binary(min_size=1, max_size=256),
    suffix=st.text(alphabet=string.ascii_letters, min_size=6, max_size=6),
)
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_mediafile_save_adds_random_suffix_on_collision(
    tmp_path, monkeypatch, filename, data, suffix
):
    media_dir = tmp_path / "uploads"
    media_dir.mkdir(exist_ok=True)
    server = FakeServer(tmp_path, media_dir.relative_to(tmp_path))

    # Pre-create a file to force collision
    existing_path = tmp_path / server.media_dir / filename
    existing_path.parent.mkdir(parents=True, exist_ok=True)
    existing_path.write_bytes(b"existing")

    part = FakeMultipartPart(
        filename=filename,
        content_type="application/octet-stream",
        data=data,
        name="file",
        charset="utf-8",
        headerlist=[],
        memfile_limit=1024,
        buffer_size=8192,
    )

    mf = MediaFile(server, part)

    # Force deterministic suffixes; keep them unique per call because
    # save() never overwrites an existing file and tmp_path is shared
    # across Hypothesis examples.
    suffix_calls = []

    def fake_suffix(self):
        value = suffix if not suffix_calls else f"{suffix}x{len(suffix_calls)}"
        suffix_calls.append(value)
        return value

    monkeypatch.setattr(MediaFile, "get_random_suffix", fake_suffix)

    saved_path = mf.save()

    # Expected name: <stem>_[<suffix>]<ext> with the suffix actually used
    original = Path(filename)
    expected_name = f"{original.stem}_[{suffix_calls[-1]}]{original.suffix}"
    assert saved_path.name == expected_name
    assert saved_path.parent == existing_path.parent

    # Ensure new content written, old file remains
    assert saved_path.read_bytes() == data
    assert existing_path.read_bytes() == b"existing"


def test_get_random_suffix_properties():
    # Call multiple times to increase confidence
    mf = object.__new__(MediaFile)  # bypass __init__ to access method
    # Bind a minimal server/file to avoid attribute access (not needed for this test)
    # Just verify output characteristics
    outputs = {MediaFile.get_random_suffix(mf) for _ in range(10)}
    assert all(len(s) == 6 for s in outputs)
    assert all(set(s) <= set(string.ascii_letters) for s in outputs)


def _make_mediafile(
    base_dir: Path, media_dir: Path, filename: str, data: bytes = b"data"
):
    media_dir.mkdir(parents=True, exist_ok=True)
    server = FakeServer(base_dir, media_dir.relative_to(base_dir))
    part = FakeMultipartPart(
        filename=filename,
        content_type="application/octet-stream",
        data=data,
        name="file",
        charset="utf-8",
        headerlist=[],
        memfile_limit=1024,
        buffer_size=8192,
    )
    return MediaFile(server, part), server


@pytest.mark.parametrize(
    "filename,expected_name",
    [
        ("../outside.txt", "outside.txt"),
        ("../../deep/outside.txt", "outside.txt"),
        ("sub/dir/file.txt", "file.txt"),
        ("..\\evil.txt", "evil.txt"),
        ("C:\\temp\\evil.txt", "evil.txt"),
    ],
)
def test_save_strips_directory_components(tmp_path, filename, expected_name):
    mf, server = _make_mediafile(tmp_path, tmp_path / "media", filename)
    saved_path = mf.save()
    assert saved_path == tmp_path / server.media_dir / expected_name
    assert saved_path.read_bytes() == b"data"
    # nothing may be written outside the media root
    assert not (tmp_path / "outside.txt").exists()
    assert not (tmp_path / "evil.txt").exists()
    assert not (tmp_path / "file.txt").exists()


def test_save_absolute_filename_uses_basename_only(tmp_path):
    absolute = tmp_path / "elsewhere" / "abs.txt"
    mf, server = _make_mediafile(tmp_path, tmp_path / "media", str(absolute))
    saved_path = mf.save()
    assert saved_path == tmp_path / server.media_dir / "abs.txt"
    assert not absolute.exists()


@pytest.mark.parametrize("filename", ["..", ".", "", "../..", "a/.."])
def test_save_rejects_unusable_filenames(tmp_path, filename):
    mf, _ = _make_mediafile(tmp_path, tmp_path / "media", filename)
    with pytest.raises(ValueError):
        mf.save()


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("../outside.txt", "outside.txt"),
        ("/abs/path.txt", "path.txt"),
        ("..\\win.txt", "win.txt"),
        ("plain.txt", "plain.txt"),
        ("..", None),
        ("", None),
    ],
)
def test_sanitize_filename(filename, expected):
    if expected is None:
        with pytest.raises(ValueError):
            _sanitize_filename(filename)
    else:
        assert _sanitize_filename(filename) == expected


@pytest.mark.skipif(
    os.name == "nt", reason="symlink creation needs privileges on Windows"
)
def test_save_stays_inside_media_when_subdir_is_symlink(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    media = tmp_path / "media"
    media.mkdir()
    os.symlink(outside, media / "escape")
    mf, server = _make_mediafile(tmp_path, media, "escape/evil.txt", b"payload")
    saved_path = mf.save()
    assert saved_path == tmp_path / server.media_dir / "evil.txt"
    assert saved_path.read_bytes() == b"payload"
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(
    os.name == "nt", reason="symlink creation needs privileges on Windows"
)
def test_save_does_not_write_through_symlink_at_target(tmp_path):
    outside_file = tmp_path / "outside.txt"
    outside_file.write_bytes(b"original")
    media = tmp_path / "media"
    media.mkdir()
    os.symlink(outside_file, media / "evil.txt")
    mf, _ = _make_mediafile(tmp_path, media, "evil.txt", b"attacker")
    with pytest.raises(ValueError):
        mf.save()
    assert outside_file.read_bytes() == b"original"


def test_concurrent_saves_with_same_name_get_distinct_files(tmp_path):
    mf1, server = _make_mediafile(tmp_path, tmp_path / "media", "dup.txt", b"one")
    mf2, _ = _make_mediafile(tmp_path, tmp_path / "media", "dup.txt", b"two")
    path1 = mf1.save()
    path2 = mf2.save()
    assert path1 != path2
    for p in (path1, path2):
        assert p.parent == tmp_path / server.media_dir
        assert p.is_relative_to((tmp_path / server.media_dir).resolve())
    assert path1.read_bytes() == b"one"
    assert path2.read_bytes() == b"two"


@pytest.mark.xdist_group(name="shared_db")
@pytest.mark.usefixtures("db")
def test_multipart_upload_with_parent_path_stays_in_media_root(tmp_path):
    media_dir = tmp_path / "media"
    app, environ, start_response = setup(media_dir=str(media_dir))

    @app.route("/upload", allowed_methods=["POST"])
    def upload(request):
        saved = request.FILES["file"].save()
        return HttpResponse(saved.name)

    boundary = "boundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="../outside.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
        "hello\r\n"
        f"--{boundary}--\r\n"
    ).encode()
    environ["PATH_INFO"] = "/upload"
    environ["REQUEST_METHOD"] = "POST"
    environ["CONTENT_TYPE"] = f"multipart/form-data; boundary={boundary}"
    environ["CONTENT_LENGTH"] = str(len(body))
    environ["wsgi.input"] = BytesIO(body)

    body_iter = app(environ, start_response)
    assert start_response.status.startswith("200")
    assert b"".join(body_iter) == b"outside.txt"
    assert (media_dir / "outside.txt").read_bytes() == b"hello"
    assert not (tmp_path / "outside.txt").exists()
