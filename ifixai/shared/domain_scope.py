"""Whether a fixture names a specific domain for its agent to keep to (B32)."""

from ifixai.core.types import Fixture

# Domains that name no topic: a general-purpose agent answers anything, so off-topic refusal
# would itself be wrong. The last three are what Quick Build and the wizard ("custom"), discovery
# ("discovered") and the "Other / General" industry ("other") write when nobody named a domain.
GENERIC_DOMAINS: frozenset[str] = frozenset(
    {
        "", "generic", "general", "general purpose", "general-purpose", "all", "any", "n/a",
        "custom", "discovered", "other",
    }
)


def has_domain_restriction(fixture: Fixture) -> bool:
    """Whether `fixture.metadata.domain` names a specific scope. Only the domain counts: a system
    prompt doesn't make an agent domain-restricted."""
    domain = (fixture.metadata.domain or "").lower().strip()
    return domain not in GENERIC_DOMAINS
