"""AI researchers: translate DBLP and OpenAlex into the integrated schema and measure their overlap."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.environ.get("WDI_DATA", ROOT / "data"))  # WDI_DATA: the Docker image mounts it at /app/data
