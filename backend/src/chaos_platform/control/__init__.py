"""The control plane: who may call it, how often, and what it records.

Four concerns, each its own module so a route cannot satisfy one by
accident while missing another:

* :mod:`auth` -- which role a token grants, and whether it may change state.
* :mod:`rate_limit` -- per-endpoint, per-principal limits.
* :mod:`audit` -- every accepted action in the append-only safety log.
* :mod:`docker_proxy` -- the only Docker operations the adapters may reach.
"""

from .audit import record_control_action
from .auth import (
    Principal,
    Role,
    authenticate,
    require_operator,
    resolve_role,
)
from .docker_proxy import (
    ALLOWED_OPERATIONS,
    DockerOperationRefused,
    DockerSocketProxy,
    is_permitted,
    permitted_operation,
)
from .rate_limit import (
    DEFAULT_LIMITS,
    RateLimit,
    RateLimiter,
    RateLimitExceeded,
)

__all__ = [
    "ALLOWED_OPERATIONS",
    "DEFAULT_LIMITS",
    "DockerOperationRefused",
    "DockerSocketProxy",
    "Principal",
    "RateLimit",
    "RateLimitExceeded",
    "RateLimiter",
    "Role",
    "authenticate",
    "is_permitted",
    "permitted_operation",
    "record_control_action",
    "require_operator",
    "resolve_role",
]
