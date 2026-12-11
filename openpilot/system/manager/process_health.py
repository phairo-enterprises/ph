"""Shared process-failure policy. No imports from the optional trail stack."""

TRAIL_SERVICES = frozenset({"worldtraild", "worldtrailwifi", "worldtrailphone"})
# Preserve the upstream mapd exception. Unknown services remain critical.
NON_DRIVING_SERVICES = TRAIL_SERVICES | {"mapd"}


def missing_processes(processes) -> list[str]:
  return [p.name for p in processes if p.shouldBeRunning and not p.running]


def driving_failures(missing) -> list[str]:
  return [name for name in missing if name not in NON_DRIVING_SERVICES]
