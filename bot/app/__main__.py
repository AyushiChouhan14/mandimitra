"""Allow ``python -m app`` from the ``bot/`` directory."""

from app.main import main

raise SystemExit(main())
