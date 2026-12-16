"""Child process: reads one document from stdin, writes parsed JSON to stdout. No network use."""
import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.ingest.parsers import ParseError, parse_bytes, to_json  # noqa: E402


def main() -> None:
    try:
        import resource  # POSIX only

        resource.setrlimit(resource.RLIMIT_AS, (2_000_000_000, 2_000_000_000))
    except (ImportError, ValueError, OSError):
        pass
    request = json.loads(sys.stdin.buffer.read())
    try:
        out = to_json(parse_bytes(base64.b64decode(request["body"]), request["content_type"], request["max_pages"]))
    except ParseError as exc:
        out = json.dumps({"error": str(exc)})
    except BaseException as exc:  # hostile input must not leak a traceback as output
        out = json.dumps({"error": f"Parser error: {type(exc).__name__}"})
    sys.stdout.buffer.write(out.encode("utf-8"))


if __name__ == "__main__":
    main()
