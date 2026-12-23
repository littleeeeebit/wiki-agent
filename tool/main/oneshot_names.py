"""A planned test's name matched against a JUnit case name.

Shared by the contract checks and the slice plan: a leaf module, imported by both, so neither imports the other.
"""


def named(name: str, case: str) -> bool:
    """A testcase's name is the planned `name`, in any case, or a parameter case of it (`name[…]`, `name (…)`)."""

    case, name = case.lower(), name.lower()
    return case == name or (case.startswith(name + "[") and case.endswith("]")
                            or case.startswith(name + " (") and case.endswith(")"))
