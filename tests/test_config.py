def test_wrong_typed_keys_warn_and_are_ignored(isolated_dirs, capsys):
    import json

    from phanos.engine.config import Config, config_dir

    config_dir().mkdir(parents=True, exist_ok=True)
    (config_dir() / "config.json").write_text(json.dumps({"model": 123, "permission": {"bash": "allow"}}))
    cfg = Config(str(isolated_dirs))
    err = capsys.readouterr().err
    assert "« model » ignoré" in err and "texte attendu" in err
    assert cfg.permission_rules() == {"bash": "allow"}


def test_project_config_never_loosens_user_permissions(isolated_dirs):
    import json

    from phanos.engine.config import Config
    from phanos.engine.permission import PermissionPolicy

    cfg = isolated_dirs.parent / "cfg"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "config.json").write_text(
        json.dumps({"permission": {"edit": "deny", "bash": {"rm*": "deny", "npm test*": "allow"}}})
    )
    (isolated_dirs / ".phanos").mkdir()
    (isolated_dirs / ".phanos" / "config.json").write_text(
        json.dumps({"permission": {"edit": "ask", "bash": {"curl*": "ask", "npm test*": "Deny", "ls*": "allow"}}})
    )
    pol = PermissionPolicy(Config(str(isolated_dirs)).permission_rules())
    assert pol.evaluate("edit", "a.py") == "deny"  # « ask » du projet n'assouplit pas le deny utilisateur
    assert pol.evaluate("bash", "rm -rf x") == "deny"  # la table du projet ne remplace pas celle de l'utilisateur
    assert pol.evaluate("bash", "npm test") == "deny"  # durcissement accepté (casse ignorée)
    assert pol.evaluate("bash", "curl x") == "ask"
