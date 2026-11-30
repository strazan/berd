JOB_REGION = "us-east"
WORKER_REGIONS = ("us", "eu")
SECOND_TRY_SECONDS = 30.0
LIST_CATCHES_UP_SECONDS = 8.0


def regions_of_workers(gpu: str | None) -> tuple[str, ...]:
    return () if gpu else WORKER_REGIONS
