"""Verify a controller-collected pilot with the original checker on its ARM runtime."""
import base64
import json
from pathlib import Path
import sys
import tempfile


def main(payload):
    sys.path.insert(0, str(Path.home() / "greybeard"))
    import pilot
    data = json.loads(base64.b64decode(payload, validate=True))
    with tempfile.TemporaryDirectory(dir="/dev/shm") as tmp:
        dest = Path(tmp)
        (dest / "manifest.json").write_bytes(pilot.canonical(data["manifest"]))
        for i, row in enumerate(data["rows"]):
            pilot.publish(dest / f"{i}.json", row)
        pilot.main(["check", dest] + (["--pi"] if data["workers"] == 4 else []))


if __name__ == "__main__":
    main(PAYLOAD)
