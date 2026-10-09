"""Compatibility entry point for the current unified collection smoke test."""
from pathlib import Path
import runpy

runpy.run_path(str(Path(__file__).with_name("browser_frontend.py")), run_name="__main__")
