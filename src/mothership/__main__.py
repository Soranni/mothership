"""`python3 -m mothership` (with src/ on the path) is the same as the `mothership` program in the clone."""

import sys

from .cli import main

sys.exit(main())
