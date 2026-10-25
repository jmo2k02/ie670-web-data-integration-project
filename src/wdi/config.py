"""The parameters in config.yaml (repo root, git-ignored; WDI_CONFIG points to another file).

Without config.yaml the template config.example.yaml is used.
"""

import os
from pathlib import Path

import yaml

from wdi import ROOT

PATH = Path(os.environ.get("WDI_CONFIG", ROOT / "config.yaml"))
if not PATH.exists():
    PATH = ROOT / "config.example.yaml"
CONFIG = yaml.safe_load(PATH.read_text(encoding="utf-8"))
DBLP, OPENALEX, OVERLAP = CONFIG["dblp"], CONFIG["openalex"], CONFIG["overlap"]
