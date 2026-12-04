"""Self-hosted RiftLab server (M1 foundation, M2 archive, M3 identity, M4 desktop views). The desktop application does not
import this package."""

SERVER_VERSION = "0.9.0.dev1"
# Client compatibility contract (``GET /v1/compat``): the API generation and the oldest desktop that understands it.
# Raise API_REVISION for additive changes the desktop relies on; MINIMUM_DESKTOP when old desktops would misbehave.
API_GENERATION = 1
API_REVISION = 3  # 1: M3 identity and analytics sections; 2: M4 desktop views, refresh failure reasons; 3: M5 sync
MINIMUM_DESKTOP = "0.8.0"
