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
        async with app.run_test(size=(120, 40)):
            app._backend_ready = False
            app._early_prompts.clear()
            await app.submit_user_prompt("bonjour")
            self.assertEqual(app._early_prompts, ["bonjour"])
            self.assertTrue(app.is_busy)


class TestSlashMenu(unittest.IsolatedAsyncioTestCase):
    async def test_slash_lists_and_completes(self) -> None:
        from textual.widgets import Input, Static

        app = PhanosApp()
        async with app.run_test(size=(120, 40)) as pilot:
            inp = app.query_one("#prompt-input", Input)
            inp.focus()
            await pilot.press("/")
            await pilot.pause(0.1)
            menu = app.query_one("#slash-menu", Static)
            self.assertTrue(menu.display)
            self.assertIn("/help", str(menu.render()))
            await pilot.press("m", "o")
            await pilot.press("down")
            await pilot.pause(0.1)
            self.assertEqual(app._slash_pick(), "/models")
            await pilot.press("tab")
            await pilot.pause(0.1)
            self.assertEqual(inp.value, "/models ")
            self.assertFalse(menu.display)
            inp.value = "/he"
            await pilot.pause(0.1)
            await pilot.press("escape")
            self.assertFalse(menu.display)


class TestInfoCommands(unittest.IsolatedAsyncioTestCase):
    async def test_usage_permissions_config(self) -> None:
        app = PhanosApp()
        async with app.run_test(size=(120, 40)) as pilot:
            for _ in range(150):
                if app.session_id:
                    break
                await pilot.pause(0.2)
            self.assertIn("Contexte", app._usage_report("/usage"))
            self.assertIn("Coût", app._usage_report("/cost"))
            self.assertIn("bash", app._permissions_report())
            for cmd in ("/usage", "/context", "/permissions", "/config"):
                await app._handle_slash_command(cmd)


class TestCustomCommandsAndTools(unittest.IsolatedAsyncioTestCase):
    async def test_custom_command_memory_doctor(self) -> None:
        import tempfile
        from pathlib import Path

        from textual.widgets import Input

        d = Path(tempfile.mkdtemp())
        (d / ".claude/commands").mkdir(parents=True)
        (d / ".claude/commands/explique.md").write_text(
            "---\ndescription: Expliquer un fichier\n---\nExplique $ARGUMENTS"
        )
        app = PhanosApp(project_dir=str(d))
        sent: list[str] = []

        async def fake_submit(text: str) -> None:
            sent.append(text)

        async with app.run_test(size=(120, 40)) as pilot:
            app.submit_user_prompt = fake_submit  # type: ignore[method-assign]
            inp = app.query_one("#prompt-input", Input)
            inp.focus()
            await pilot.press("/", "e", "x")
            await pilot.pause(0.1)
            self.assertIn("/explique", app._slash_matches())
            self.assertIn("personnalisée", app._command_help("/explique"))
            await app._handle_slash_command("/explique main.py")
            self.assertEqual(sent, ["Explique main.py"])
            await app._handle_slash_command("/review")
            self.assertIn("git diff", sent[-1])
            app._memory("Toujours répondre en français")
            self.assertIn("- Toujours répondre en français", (d / "AGENTS.md").read_text())
            report = await app._doctor_report()
            self.assertIn("Diagnostic Phanos", report)
            self.assertIn("Commandes perso", report)
            self.assertIn("Aucun serveur MCP", await app._mcp_command(""))


class TestEditorFallback(unittest.IsolatedAsyncioTestCase):
    async def test_memory_without_suspend_support_does_not_crash(self) -> None:
        import tempfile
        from pathlib import Path

        d = Path(tempfile.mkdtemp())
        app = PhanosApp(project_dir=str(d))
        shown: list[str] = []
        async with app.run_test(size=(120, 40)):
            app._append_system_notice = lambda t, *a, **k: shown.append(t)  # type: ignore[method-assign]
            app._memory("")  # l'environnement de test ne permet pas suspend()
            app.action_open_editor()
        self.assertTrue(any("éditeur" in s for s in shown))
        self.assertTrue((d / "AGENTS.md").exists())


class TestTheme(unittest.IsolatedAsyncioTestCase):
    async def test_theme_switch_recolors_and_persists(self) -> None:
        import json
        import os
        import tempfile
        from pathlib import Path

        cfg = Path(tempfile.mkdtemp())
        old = os.environ.get("PHANOS_CONFIG_DIR")
        os.environ["PHANOS_CONFIG_DIR"] = str(cfg)
        try:
            app = PhanosApp(project_dir=tempfile.mkdtemp())
            async with app.run_test(size=(100, 30)) as pilot:
                for _ in range(150):
                    if app.session_id:
                        break
                    await pilot.pause(0.2)
                dark = app.export_screenshot()
                self.assertIn("#151412", dark.upper())  # fond sombre d'origine
                await app._handle_slash_command("/theme clair")
                await pilot.pause(0.3)
                light = app.export_screenshot().upper()
                self.assertNotIn("#151412", light)
                self.assertIn("#FAF7F2", light)
                await app._handle_slash_command("/theme inexistant")
                self.assertEqual(app._theme_filter.name, "clair")
            self.assertEqual(json.loads((cfg / "config.json").read_text())["theme"], "clair")
            app2 = PhanosApp(project_dir=tempfile.mkdtemp())
            async with app2.run_test(size=(100, 30)) as pilot:
                for _ in range(150):
                    if app2.session_id:
                        break
                    await pilot.pause(0.2)
                self.assertIn("#FAF7F2", app2.export_screenshot().upper())
        finally:
            if old is None:
                os.environ.pop("PHANOS_CONFIG_DIR", None)
            else:
                os.environ["PHANOS_CONFIG_DIR"] = old
