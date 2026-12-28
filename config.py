import os
import json
from pathlib import Path

ROOT = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) if os.name == "nt" else \
       Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))

APP_DIR = ROOT / "brcl"

CONFIG_FILE = APP_DIR / "config.json"
PID_FILE = APP_DIR / "daemon.pid"

def load_config() -> dict:
    if not CONFIG_FILE.exists(): return {"port": 8765, "macros": {}}

    with CONFIG_FILE.open("r", encoding="utf-8") as f: config = json.load(f)
    config.setdefault("port", 8765)
    config.setdefault("macros", {})

    return config

def save_config(config: dict):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    with CONFIG_FILE.open("w", encoding="utf-8") as f: json.dump(config, f, indent=2)
