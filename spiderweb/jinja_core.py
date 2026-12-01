from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from jinja2 import ChoiceLoader, Environment, FileSystemLoader, select_autoescape

if TYPE_CHECKING:
    from spiderweb import SpiderwebRouter

# Templates that ship with the framework itself. They live under a top-level
# _internal/ folder so they can't collide with user template names, and the
# folder is searched last, so users can still override them by path.
INTERNAL_TEMPLATES_DIR = Path(__file__).parent / "templates"


class SpiderwebEnvironment(Environment):
    # Contains all the normal abilities of the Jinja environment, but with a link
    # back to the server for easy access to settings and other server-related
    # information.
    def __init__(self, server=None, *args, **kwargs):
        # HTML/XML autoescaping is on by default for both file and string
        # templates. Untrusted context values are escaped; intentional HTML
        # must be marked trusted explicitly (e.g. jinja2.Markup or |safe).
        kwargs.setdefault(
            "autoescape",
            select_autoescape(
                enabled_extensions=("html", "htm", "xml"),
                default_for_string=True,
                default=True,
            ),
        )
        super().__init__(*args, **kwargs)
        self.server: SpiderwebRouter = server


def create_template_environment(
    server: "SpiderwebRouter" = None,
    templates_dirs: Sequence[str | Path] | None = None,
    **env_args,
) -> SpiderwebEnvironment:
    # Build the file-based template environment. The user's own directories are
    # searched first in the order given, and the internal templates directory is
    # appended last as a lowest-priority fallback, which matches Django's behavior
    # of letting project templates override app templates by path.
    loaders = []
    if templates_dirs:
        loaders.append(FileSystemLoader(list(templates_dirs)))
    loaders.append(FileSystemLoader(str(INTERNAL_TEMPLATES_DIR)))
    return SpiderwebEnvironment(loader=ChoiceLoader(loaders), server=server, **env_args)
