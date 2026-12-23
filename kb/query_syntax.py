"""Shared query grammar for explicit numeric constraints."""

# Equality only. Callers must reject unparsed comparisons rather than drop the number.
EQUALITY = (
    r"(?:(?:应[该当]?|必须|需要?|须)\s*)?(?:为|是|等于)"
    r"|is|equals?|(?:should|must|needs?\s+to)\s+(?:be(?:\s+equal\s+to)?|equal)"
)
