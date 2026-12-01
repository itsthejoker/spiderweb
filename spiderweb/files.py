import os
import random
import string
from pathlib import Path, PurePath

from multipart import MultipartPart

#: Maximum attempts to find a collision-free storage name in MediaFile.save().
MAX_SAVE_ATTEMPTS = 100


def _sanitize_filename(filename) -> str:
    """Reduce an untrusted client filename to a single safe path component.

    Directory components (including absolute paths, ``..``, and Windows-style
    backslash separators) are stripped; only the final basename is kept.
    """
    if not filename:
        raise ValueError("Uploaded file has no filename.")
    name = str(filename).replace("\\", "/").rsplit("/", 1)[-1]
    if name in ("", ".", "..") or "\x00" in name:
        raise ValueError(f"Unsafe uploaded filename: {filename!r}")
    return name


class MediaFile:
    # This class acts as a sort of container for uploaded files.
    # Rather than trying to subclass the MultipartPart class and deal with
    # the complexities of multipart parsing, we just use this class to
    # add the save functionality for the media folder. Also makes the most
    # common attributes available directly on the instance.
    def __init__(self, server, multipart_part: MultipartPart):
        self._file: MultipartPart = multipart_part
        self.filename: str = self._file.filename
        self.content_type: str = self._file.content_type
        self.server = server
        #: Part size in bytes.
        self.size = self._file.size
        #: Part name.
        self.name = self._file.name
        #: Charset as defined in the part header, or the parser default charset.
        self.charset = self._file.charset
        #: All part headers as a list of (name, value) pairs.
        self.headerlist = self._file.headerlist

        self.memfile_limit = self._file.memfile_limit
        self.buffer_size = self._file.buffer_size

    def get_random_suffix(self) -> str:
        """Generate a random 6 character suffix."""
        return "".join(random.choices(string.ascii_letters, k=6))

    def save(self) -> Path:
        """Save the uploaded content inside the configured media directory.

        The client-supplied filename is untrusted metadata: it is reduced to a
        single safe basename, the resolved destination must stay inside the
        media root (symlinks included), and storage names are claimed with
        exclusive creation so concurrent saves cannot collide or overwrite.
        Returns the path of the saved file.
        """
        base = Path(self.server.BASE_DIR / self.server.media_dir)
        media_root = base.resolve()
        safe_name = _sanitize_filename(self._file.filename)
        resolved = (base / safe_name).resolve(strict=False)
        if not resolved.is_relative_to(media_root):
            raise ValueError(
                f"Uploaded filename {self._file.filename!r} resolves outside"
                f" the media directory."
            )
        media_root.mkdir(parents=True, exist_ok=True)
        original = PurePath(safe_name)
        path = resolved
        for _ in range(MAX_SAVE_ATTEMPTS):
            try:
                # Claim the name atomically; save_as() then writes into the
                # file we exclusively created.
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            except FileExistsError:
                # If the file already exists, append a random suffix to the filename
                suffix = self.get_random_suffix()
                path = resolved.with_name(
                    f"{original.stem}_[{suffix}]{original.suffix}"
                )
                continue
            os.close(fd)
            self._file.save_as(path)
            return base / path.name
        raise RuntimeError(
            f"Could not find a collision-free name for {safe_name!r} after"
            f" {MAX_SAVE_ATTEMPTS} attempts."
        )

    def read(self):
        return self._file.file.read()

    def seek(self, offset: int, whence: int = 0):
        return self._file.file.seek(offset, whence)
