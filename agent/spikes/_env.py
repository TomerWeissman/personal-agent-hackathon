"""Load ~/hack/.env into os.environ without printing anything."""
import os
from pathlib import Path
from dotenv import load_dotenv
load_dotenv(Path.home() / "hack" / ".env", override=False)
def has(k): return bool(os.environ.get(k))
