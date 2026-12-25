"""Group-name folding for the static visibility map (AUTH_VISIBILITY_STATIC_GROUPS).

Configured group names and token group names match case-insensitively, but only
over ASCII: str.lower() also folds Unicode look-alikes onto ordinary letters (the
Kelvin sign K onto k, for example), and a token group spelled with one of those
would receive the namespaces of a configured group it was never meant to name.
A leading "/" is ignored, as it always was.
"""


def fold_group(name: str) -> str:
    """Lower ASCII letters of a group name; every other character is taken as it is."""
    return "".join(c.lower() if "A" <= c <= "Z" else c for c in name.strip().lstrip("/"))
