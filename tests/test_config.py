def test_wrong_typed_keys_warn_and_are_ignored(isolated_dirs, capsys):
    import json

    from phanos.engine.config import Config, config_dir

    config_dir().mkdir(parents=True, exist_ok=True)
    (config_dir() / "config.json").write_text(json.dumps({"model": 123, "permission": {"bash": "allow"}}))
    cfg = Config(str(isolated_dirs))
    err = capsys.readouterr().err
    assert "« model » ignoré" in err and "texte attendu" in err
    assert cfg.permission_rules() == {"bash": "allow"}
