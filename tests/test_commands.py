from phanos.engine.commands import load_commands


def test_custom_commands_from_all_locations(tmp_path, monkeypatch):
    monkeypatch.setenv("PHANOS_CONFIG_DIR", str(tmp_path / "cfg"))
    (tmp_path / ".phanos/commands").mkdir(parents=True)
    (tmp_path / ".phanos/commands/fix.md").write_text("---\ndescription: Corrige un bug\n---\nCorrige : $ARGUMENTS")
    (tmp_path / ".claude/commands/git").mkdir(parents=True)
    (tmp_path / ".claude/commands/git/commit.md").write_text("# Faire un commit\nMessage $1 puis $2")
    (tmp_path / ".claude/commands/fix.md").write_text("ignoré, .phanos l'emporte")
    (tmp_path / "cfg/commands").mkdir(parents=True)
    (tmp_path / "cfg/commands/plain.md").write_text("Explique ce code")
    cmds = load_commands(tmp_path)
    assert set(cmds) == {"/fix", "/git:commit", "/plain"}
    assert cmds["/fix"].description == "Corrige un bug"
    assert cmds["/fix"].render("le login") == "Corrige : le login"
    assert cmds["/git:commit"].description == "Faire un commit"
    assert cmds["/git:commit"].render("a b").endswith("Message a puis b")
    assert cmds["/plain"].render("main.py") == "Explique ce code\n\nmain.py"
