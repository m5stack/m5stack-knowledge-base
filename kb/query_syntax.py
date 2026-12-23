"""Shared query grammar for explicit numeric constraints."""

# Equality only. Callers must reject unparsed comparisons rather than drop the number.
EQUALITY = (
    r"(?:(?:要求|应[该当]?|必须|需要?|须)\s*)?(?:为|是|等于)"
    r"|(?:is|be)(?:\s+equal\s+to)?|equals?(?:\s+to)?"
    r"|(?:should|must|needs?\s+to|is\s+required\s+to)\s+(?:be(?:\s+equal\s+to)?|equal)"
)
