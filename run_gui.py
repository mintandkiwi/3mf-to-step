"""Run the GUI directly from a source checkout."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent / "src"))

from three_mf_to_step.gui import main  # noqa: E402


if __name__ == "__main__":
    main()
