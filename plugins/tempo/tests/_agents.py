"""An agent's whole text: its definition, then the Mode files of its role, in the order tempo_prompt.MODE_FILES names them."""
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN / "skills" / "orchestrator" / "scripts"))
import tempo_prompt  # noqa: E402


def mode_files(role):
    """The Mode files of a role, each one once."""
    names = dict.fromkeys(name for (r, _), files in tempo_prompt.MODE_FILES.items() if r == role for name in files)
    return [PLUGIN / "modes" / f"{name}.md" for name in names]


def text(role):
    return "\n".join(p.read_text(encoding="utf-8") for p in [PLUGIN / "agents" / f"{role}.md", *mode_files(role)])
