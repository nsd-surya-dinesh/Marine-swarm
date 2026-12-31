"""Communication-security *interface only* for the simulated MESH plugin.

No transport-layer security, authentication, signature scheme or encryption is
implemented here.  Every hook is fail-closed and reports the frozen
``HealthStatus.NOT_IMPLEMENTED`` value.  A future implementation must override
the hooks and add its capabilities to ``IMPLEMENTED_CAPABILITIES`` before any
supported status may be reported; until then nothing may claim TLS, mutual
auth, signed messages or encryption.  All traffic in this domain is simulated
in-process data.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

from ss_droneos.sdk.contracts import HealthStatus


class SecurityCapability(str, Enum):
    """Security features the MESH domain might eventually offer."""

    TLS = "TLS"
    MUTUAL_AUTH = "MUTUAL_AUTH"
    MESSAGE_SIGNING = "MESSAGE_SIGNING"
    ENCRYPTION = "ENCRYPTION"


@dataclass(frozen=True)
class SecurityResult:
    """Fail-closed result of a security hook; never implies protection."""

    capability: SecurityCapability
    supported: bool = False
    status: HealthStatus = HealthStatus.NOT_IMPLEMENTED
    allowed: bool = False
    reason: str = "no security implementation in this simulated domain"
    simulated: bool = True


class SecurityPolicy:
    """Interface stub for communication security.

    Extension point: a subclass may implement a real hook (for example an
    actual signature verifier) and list the corresponding capability in
    ``IMPLEMENTED_CAPABILITIES``.  The base implementation reports
    ``NOT_IMPLEMENTED`` for every capability and denies every operation.
    """

    IMPLEMENTED_CAPABILITIES: frozenset[SecurityCapability] = frozenset()

    _HOOK_BY_CAPABILITY = {
        SecurityCapability.MUTUAL_AUTH: "validate",
        SecurityCapability.MESSAGE_SIGNING: "sign",
        SecurityCapability.TLS: "verify",
        SecurityCapability.ENCRYPTION: "sign",
    }

    def is_implemented(self, capability: SecurityCapability) -> bool:
        """True only when a capability is declared *and* its hook overridden."""

        hook_name = self._HOOK_BY_CAPABILITY.get(capability)
        if capability not in self.IMPLEMENTED_CAPABILITIES or hook_name is None:
            return False
        base_hook = getattr(SecurityPolicy, hook_name, None)
        return getattr(type(self), hook_name, None) is not base_hook

    def capability_status(self, capability: SecurityCapability) -> SecurityResult:
        """Report a capability's status without implying it is available."""

        if self.is_implemented(capability):
            return SecurityResult(
                capability=capability,
                supported=True,
                status=HealthStatus.OK,
                allowed=False,
                reason="implementation present; consult the specific hook",
            )
        return SecurityResult(capability=capability)

    def supported_capabilities(self) -> tuple[SecurityCapability, ...]:
        return tuple(
            capability
            for capability in SecurityCapability
            if self.is_implemented(capability)
        )

    def validate(self, message: Any = None, **_: Any) -> SecurityResult:
        """Authentication/authorisation check hook (not implemented)."""

        return self._not_implemented(SecurityCapability.MUTUAL_AUTH, "authentication")

    def sign(self, payload: Any = None, **_: Any) -> SecurityResult:
        """Message-signing hook (not implemented)."""

        return self._not_implemented(SecurityCapability.MESSAGE_SIGNING, "signing")

    def verify(
        self,
        payload: Any = None,
        signature: Optional[Any] = None,
        **_: Any,
    ) -> SecurityResult:
        """Signature/TLS verification hook (not implemented)."""

        return self._not_implemented(SecurityCapability.TLS, "TLS/auth verification")

    @staticmethod
    def _not_implemented(capability: SecurityCapability, feature: str) -> SecurityResult:
        return SecurityResult(
            capability=capability,
            supported=False,
            status=HealthStatus.NOT_IMPLEMENTED,
            allowed=False,
            reason=f"{feature} is NOT_IMPLEMENTED in this simulated domain",
        )

    def summary(self) -> dict[str, object]:
        """Honest status report: nothing is implemented or encrypted."""

        return {
            "simulated": True,
            "tls": HealthStatus.NOT_IMPLEMENTED.value,
            "authentication": HealthStatus.NOT_IMPLEMENTED.value,
            "message_signing": HealthStatus.NOT_IMPLEMENTED.value,
            "encryption": HealthStatus.NOT_IMPLEMENTED.value,
            "supported_capabilities": [c.value for c in self.supported_capabilities()],
            "encrypted": False,
        }


__all__ = ["SecurityCapability", "SecurityPolicy", "SecurityResult"]
