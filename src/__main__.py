"""Allow ``python -m src`` as a shortcut for ``python -m src.analyzer``."""

import sys

from src.analyzer import main

sys.exit(main())
