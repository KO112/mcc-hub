"""MCC Hub: a FastAPI web app for trimming, renaming & encoding MCC clips, and Halo 3 carnage report stats.

Run with `pythonw -m mcc_hub` from the folder above this one (see `__main__.py`), then open http://localhost:11200
"""

# Standard
import pathlib

ROOT_DIR = pathlib.Path(__file__).resolve().parent.parent  # The repo, with static/ & data/ next to this package
STATIC_DIR = ROOT_DIR / "static"  # The pages
DATA_DIR = ROOT_DIR / "data"  # Everything the app reads & writes besides the clips (see CLAUDE.md)
