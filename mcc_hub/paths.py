"""The app's folders. The clips live elsewhere (see clip_library)."""

# Standard
import pathlib

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent  # The repo, with static/ & data/ next to this package
STATIC_DIR = ROOT_DIR / "static"                           # The pages
DATA_DIR = ROOT_DIR / "data"                               # Everything the app reads & writes besides the clips (see CLAUDE.md)
