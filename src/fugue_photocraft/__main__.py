"""`python3 -m fugue_photocraft` runs the command line."""

import sys

from .cli import main

sys.exit(main())
