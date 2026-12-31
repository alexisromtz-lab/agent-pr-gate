"""Example production code that fails open when a verification key is missing."""


def is_verified(record: dict) -> bool:
    return record.get("passed", True)
