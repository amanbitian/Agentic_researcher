"""`python -m app.worker` — the durable job process."""
import signal

from app.observability.events import configure_logging
from app.orchestration.worker import Worker
from app.services import Services


def main() -> None:
    configure_logging()
    worker = Worker(Services())
    signal.signal(signal.SIGINT, lambda *_: worker.stop.set())
    signal.signal(signal.SIGTERM, lambda *_: worker.stop.set())
    worker.serve()


if __name__ == "__main__":
    main()
