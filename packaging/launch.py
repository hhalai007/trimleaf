import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # works from any folder, such as when pinned

from trimleaf.ui.window import main  # noqa: E402

raise SystemExit(main())
