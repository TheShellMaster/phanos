"""Headless Textual TUI tests for PhanosApp, PetitPhenix, ClaudeToolWidget, ClaudeStarSpinner, and Modals."""

from __future__ import annotations

import unittest

from phanos.ui.app import PhanosApp
from phanos.ui.modals import ModelSelectModal, ProviderManagerModal
from phanos.ui.widgets.claude_tools.star_spinner import ClaudeStarSpinner
from phanos.ui.widgets.claude_tools.tool_call_widget import ClaudeToolWidget
from phanos.ui.widgets.phoenix.petit_phenix import PetitPhenix


class TestPhanosTUI(unittest.IsolatedAsyncioTestCase):
    async def test_tui_banner_tools_spinner_and_modals(self) -> None:
        app = PhanosApp(animate_phoenix=True)
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause(0.2)

            # 1. Verify PetitPhenix is mounted and renders Braille art
            phenix = app.query_one("#petit-phenix", PetitPhenix)
            art = phenix.render_plain()
            self.assertEqual(len(art.split("\n")), 4)
            phenix.set_activity("tool")
            frames = set()
            for _ in range(6):
                phenix.step_once()
                frames.add(phenix.render_plain())
            self.assertGreater(len(frames), 3)

            # 2. Verify Claude Code Tool Widgets (Bash, Read, Update diff)
            await app._handle_part_updated(
                "prt_tool_1",
                "tool",
                {
                    "id": "prt_tool_1",
                    "callID": "call_bash_1",
                    "tool": "bash",
                    "state": {
                        "status": "completed",
                        "input": {"command": "pytest -q"},
                        "output": "line 1\nline 2\nline 3\nline 4\nline 5\nline 6\nline 7",
                    },
                },
            )
            await app._handle_part_updated(
                "prt_tool_2",
                "tool",
                {
                    "id": "prt_tool_2",
                    "callID": "call_edit_1",
                    "tool": "edit",
                    "state": {
                        "status": "completed",
                        "input": {
                            "filePath": "phanos/cli.py",
                            "oldString": "version = '0.0.1'\n",
                            "newString": "version = '0.1.0'\nprint('ready')\n",
                        },
                        "output": "Updated file",
                    },
                },
            )
            await pilot.pause(0.1)

            tool_widgets = list(app.query(ClaudeToolWidget))
            self.assertEqual(len(tool_widgets), 2)

            # Verify Claude Code symbols ⏺ (\u23fa) and ⎿ (\u23bf)
            bash_rendered = str(tool_widgets[0].render())
            self.assertIn("⏺ Bash(pytest -q)", bash_rendered)
            self.assertIn("⎿", bash_rendered)
            self.assertIn("ctrl+o pour déplier", bash_rendered)

            edit_rendered = str(tool_widgets[1].render())
            self.assertIn("⏺ Update(phanos/cli.py)", edit_rendered)
            self.assertIn("+2", edit_rendered)
            self.assertIn("-1", edit_rendered)

            # 3. Test ctrl+o expansion toggle
            await pilot.press("ctrl+o")
            await pilot.pause(0.05)
            self.assertTrue(tool_widgets[0].expanded)
            self.assertIn("line 7", str(tool_widgets[0].render()))

            # 4. Verify ClaudeStarSpinner
            spinner = app.query_one("#claude-spinner", ClaudeStarSpinner)
            spinner.start("Forge…")
            spinner.tokens_count = 128
            spinner._tick()
            spin_txt = str(spinner.render())
            self.assertIn("Forge…", spin_txt)
            self.assertIn("esc pour interrompre", spin_txt)
            self.assertIn("128 tokens", spin_txt)
            spinner.stop()

            # 5. Test /model modal
            await app._handle_slash_command("/model")
            await pilot.pause(0.1)
            self.assertIsInstance(app.screen, ModelSelectModal)
            await pilot.press("escape")
            await pilot.pause(0.1)

            # 6. Test /provider modal
            await app._handle_slash_command("/provider")
            await pilot.pause(0.1)
            self.assertIsInstance(app.screen, ProviderManagerModal)
            await pilot.press("escape")
            await pilot.pause(0.1)


if __name__ == "__main__":
    unittest.main()


class TestEarlyPrompt(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_before_backend_ready_is_queued(self) -> None:
        app = PhanosApp()
        async with app.run_test(size=(120, 40)) as pilot:
            app._backend_ready = False
            await app.submit_user_prompt("bonjour")
            await pilot.pause(0.1)
            self.assertEqual(app._early_prompts, ["bonjour"])
            self.assertTrue(app.is_busy)
