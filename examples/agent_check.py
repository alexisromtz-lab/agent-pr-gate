"""Example production code with an explicit failure when verification is missing."""


def is_verified(record: dict) -> bool:
    return record["passed"] is True
