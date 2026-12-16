"""Approved local and hosted Novus artwork. Keep environment override compatibility."""
import os
from pathlib import Path

ASSET_KEYS = {"reqs": "NOVUS_REQS_ART", "trial": "NOVUS_TRIAL_ART",
              "icon": "NOVUS_ICON_ART", "banner": "NOVUS_BANNER_ART"}
ROOT = Path(__file__).resolve().parent
DEFAULT_ASSETS = {"reqs": "reqs.png", "trial": "rpp.png"}
# Reuse the canonical animated artwork already hosted by Novus Apex.
PUBLIC_ASSETS = "https://raw.githubusercontent.com/jerwilson07/Novus-Apex/main/assets"
ARTWORK_URLS = {
    "icon": f"{PUBLIC_ASSETS}/Novus_Animated.webp",
    "static_icon": "https://raw.githubusercontent.com/jerwilson07/Novus-Sync/main/assets/novus-static.png",
    "banner": f"{PUBLIC_ASSETS}/Novus_Animated_Banner.webp",
}

def asset_for(name):
    raw = os.getenv(ASSET_KEYS.get(name, ""), DEFAULT_ASSETS.get(name, "")).strip()
    if not raw:
        return None
    path = Path(raw)
    if not path.is_absolute():
        path = ROOT / path
    return path if path.is_file() else None


def novus_icon_url(guild):
    """Use the actual clan icon, never a bot avatar, with approved artwork fallback."""
    icon = getattr(guild, "icon", None)
    return getattr(icon, "url", None) or ARTWORK_URLS["icon"]
