import pytest


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    """Chaque test a ses propres dossiers de config et de données : jamais ceux de l'utilisateur."""
    monkeypatch.setenv("PHANOS_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("PHANOS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PHANOS_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("PHANOS_NO_LSP", "1")  # pas de vrai serveur de langage dans les tests
    proj = tmp_path / "proj"
    proj.mkdir()
    return proj
