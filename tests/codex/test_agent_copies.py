from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "installers/codex"))

from lib.agent_copies import ManagedAgentCopies
from lib.layout import InstallLayout
from lib.sync import InstallConflict


class ManagedAgentCopiesManifestTest(unittest.TestCase):
    """Manifest targets are accepted only inside the real managed agents directory.

    Non-strict Path.resolve does not report symlink loops (never for a looping component
    followed by "..", and for no loop at all since Python 3.13), so the manifest parser must
    fail closed on them in every supported Python version.
    """

    def setUp(self) -> None:
        self._temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self._temporary.cleanup)
        root = Path(self._temporary.name).resolve()
        self._layout = InstallLayout(root / "source", root / "codex", root / "agents-home")
        self._layout.custom_agents.mkdir(parents=True)
        source_agents = self._layout.adapter / "agents"
        source_agents.mkdir(parents=True)
        source_agents.joinpath("developer.toml").write_text('name = "developer"\n', encoding="utf-8")
        self._copies = ManagedAgentCopies(self._layout, InstallConflict)

    def _write_manifest(self, target: Path) -> None:
        entry = {"target": str(target), "source": str(target), "sha256": "0" * 64}
        content = json.dumps({"version": 1, "agents": [entry]})
        self._layout.agents_manifest.write_text(content, encoding="utf-8")

    def test_symlink_loop_in_target_parent_is_an_invalid_manifest(self) -> None:
        loop = self._layout.codex_home / "loop"
        loop.symlink_to(loop)
        # Lexically this parent collapses to the managed directory, but the path itself
        # cannot be traversed: the kernel reports ELOOP for codex/loop.
        self._write_manifest(loop / ".." / "agents" / "developer.toml")

        with self.assertRaisesRegex(InstallConflict, "manifesto de agents gerenciados inválido"):
            self._copies.preflight()

    def test_missing_agents_directory_still_accepts_a_recorded_target(self) -> None:
        target = self._layout.custom_agents / "developer.toml"
        self._write_manifest(target)
        self._layout.custom_agents.rmdir()

        self._copies.preflight()


if __name__ == "__main__":
    unittest.main()
