from collections.abc import Callable


def sweep_then_expiry[Swept](
    sweep: Callable[[], Swept], start_expiry_if_due: Callable[[], object]
) -> Swept:
    try:
        return sweep()
    finally:
        start_expiry_if_due()
