"""User-selected applicability for the live acceptance harnesses only."""

SKIPPED_TESTS = {
    31: "SKIPPED — User requested",
    32: "SKIPPED — User requested",
    39: "SKIPPED — User requested",
}
SKIPPED_DESCRIPTIONS = {
    31: "Repeat representative questions using different table and column names",
    32: "Repeat representative questions against a different relational schema",
    39: "Test questions involving missing values",
}
APPLICABLE_TESTS = frozenset(range(1, 41)) - SKIPPED_TESTS.keys()


def applicable_cases(requested):
    requested = set(requested)
    if requested - set(range(1, 41)):
        raise ValueError("Acceptance case IDs must be between 1 and 40")
    for number in sorted(requested & SKIPPED_TESTS.keys()):
        print(f"Test {number}: {SKIPPED_TESTS[number]}", flush=True)
    return requested & APPLICABLE_TESTS
