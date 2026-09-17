"""
Shared rate limiter instance (slowapi, wraps python's `limits` library).
Split into its own module so both main.py (registers it) and the routers
(decorate individual endpoints with it) can import it without a circular
import between main.py and routers/*.py.

Default: 60 requests/minute per client IP, generous enough for a frontend
polling the map but enough to stop a single client from hammering the API.
Override with API_RATE_LIMIT env var (slowapi/limits string syntax, e.g.
"120/minute" or "10/second").
"""
import os
from slowapi import Limiter
from slowapi.util import get_remote_address

DEFAULT_RATE_LIMIT = os.getenv("API_RATE_LIMIT", "60/minute")

limiter = Limiter(key_func=get_remote_address, default_limits=[DEFAULT_RATE_LIMIT])
