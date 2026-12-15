"""StreamSlinger: turn a streaming web page into a VLC-friendly HLS URL."""

import os

# The Docker image passes its build version via STREAMSLINGER_VERSION
# ("dev" for local builds); fall back to the package version.
_env_version = os.environ.get("STREAMSLINGER_VERSION", "").strip()
__version__ = _env_version if _env_version and _env_version != "dev" else "0.1.0"
