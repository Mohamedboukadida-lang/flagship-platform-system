"""Write the API's OpenAPI document: `python -m lotse.openapi console/openapi.json`.

The console's request and response types are generated from that file (spec section 15),
so it is committed, and CI runs `--check` to fail when it no longer matches the code.

The document comes from the code alone. The settings are placeholders, `.env` is not
read, nothing connects, and the paths carry no ingress prefix (`/v1/...`): the console
adds `/api` itself.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from lotse.main import create_app
from lotse.settings import Settings

# Never connected to: create_app opens nothing until its lifespan starts.
_PLACEHOLDERS: dict[str, Any] = {
    "env": "dev",
    "api_prefix": "",
    "database_url": "postgresql+asyncpg://unused@localhost/unused",
    "platform_database_url": "postgresql://unused@localhost/unused",
    "redis_url": "redis://localhost/0",
    "s3_bucket": "unused",
    "oidc_issuer": "http://localhost/unused",
    "oidc_jwks_url": "http://localhost/unused",
}


def document() -> str:
    app = create_app(Settings(_env_file=None, **_PLACEHOLDERS))
    return json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lotse.openapi", description=__doc__)
    parser.add_argument("path", type=Path, help="where the document is written or checked")
    parser.add_argument(
        "--check", action="store_true", help="exit 1 if the file differs from the code"
    )
    args = parser.parse_args(argv)
    current = document()
    if args.check:
        if not args.path.is_file() or args.path.read_text() != current:
            sys.stderr.write(
                f"{args.path} is out of date: run `make console-types` and commit the result\n"
            )
            return 1
        return 0
    args.path.parent.mkdir(parents=True, exist_ok=True)
    args.path.write_text(current)
    return 0


if __name__ == "__main__":
    sys.exit(main())
