"""Fast checks that need no network and no model: URL parsing, layering on a small hand-made graph, and the API."""
import pytest

from repo_atlas import ingest, layering


def sym(i, label, path, line, cls=False):
    n = {"id": i, "label": label, "file_type": "code", "source_file": path, "source_location": f"L{line}", "_callable": True}
    if cls:
        n["_callable_class"] = True
    return n


def file_node(i, path):
    return {"id": i, "label": path.split("/")[-1], "file_type": "code", "source_file": path, "source_location": "L1"}


def link(a, b, rel):
    return {"source": a, "target": b, "relation": rel}


GRAPH = {
    "nodes": [
        file_node("app_main", "app/main.py"), sym("dispatch", "dispatch()", "app/main.py", 3),
        file_node("auth_service", "app/auth/service.py"), sym("login", "login()", "app/auth/service.py", 5),
        sym("check", "check_pw()", "app/auth/service.py", 20),
        sym("Auth", "Auth", "app/auth/service.py", 30, cls=True), sym("Auth_ok", ".ok()", "app/auth/service.py", 32),
        file_node("store_users", "app/store/users.py"), sym("get_user", "get_user()", "app/store/users.py", 2),
        file_node("t_auth", "tests/test_auth.py"), sym("test_login", "test_login()", "tests/test_auth.py", 4),
        *[file_node(f"filler{i}", path) for i, path in enumerate(  # enough files for the app area to be split
            ["app/auth/tokens.py", "app/auth/routes.py", "app/auth/hash.py", "app/store/orders.py", "app/store/db.py"])],
        {"id": "sqlalchemy", "label": "sqlalchemy", "file_type": "concept", "source_file": "", "external": True, "type": "external"},
        {"id": "cfg", "label": "name", "file_type": "code", "source_file": "ci.yml", "source_location": "L1"},
        {"id": "r1", "label": "Checks the password hash.", "file_type": "rationale", "source_file": "app/auth/service.py", "source_location": "L21"},
    ],
    "links": [
        link("dispatch", "login", "calls"), link("login", "check", "calls"), link("check", "get_user", "calls"),
        link("test_login", "login", "calls"), link("store_users", "sqlalchemy", "imports"),
        link("Auth", "Auth_ok", "method"), link("r1", "check", "rationale_for"),
        link("auth_service", "login", "contains"),
    ],
}


@pytest.fixture(scope="module")
def built():
    return layering.build(GRAPH)


def by_id(built):
    return {n["id"]: n for n in built["nodes"]}


def test_parse_url_accepts_the_usual_forms():
    for u in ("https://github.com/pallets/flask", "https://github.com/pallets/flask.git", "github.com/pallets/flask/tree/main/src",
              "pallets/flask", "https://github.com/pallets/flask?tab=readme-ov-file", "https://github.com/pallets/flask#readme",
              "https://github.com/pallets/flask.git?x=1"):
        assert ingest.parse_url(u) == ("pallets", "flask")


@pytest.mark.parametrize("bad", ["", "https://gitlab.com/a/b", "https://github.com/a", "--upload-pack=x", "a/b/c", "file:///etc"])
def test_parse_url_rejects_everything_else(bad):
    with pytest.raises(ValueError):
        ingest.parse_url(bad)


@pytest.mark.parametrize("short", ["pallets/flask.git", "pallets/flask/", "pallets/flask.git/"])
def test_parse_url_reads_the_short_form_like_the_full_url(short):
    # "pallets/flask.git" used to become a second repository named "flask.git", whose clone then failed
    assert ingest.parse_url(short) == ("pallets", "flask")
    assert ingest.repo_id(*ingest.parse_url(short)) == "pallets__flask"


@pytest.mark.parametrize("bad", ["pallets/.git", "https://github.com/pallets/.git", "pallets/.git/"])
def test_parse_url_rejects_a_name_that_is_only_the_git_suffix(bad):
    with pytest.raises(ValueError):
        ingest.parse_url(bad)


def test_levels_and_containment(built):
    n = by_id(built)
    assert built["stats"]["levels"] == {"0": 7, "1": 9, "2": 4, "3": 4, "4": 3}
    assert "f:ci.yml" not in n                              # config files are not part of the map
    assert n["s:check"]["parent"] == "f:app/auth/service.py"
    assert n["f:app/auth/service.py"]["parent"] == "m:app/auth"
    assert n["s:check"]["anc"][2:] == ["m:app/auth", "c:app/auth", "a:app:app"]
    assert n["s:test_login"]["role"] == "tests" and n["s:login"]["role"] == "app"
    assert n["s:check"]["doc"] == "Checks the password hash."
    assert n["s:Auth_ok"]["label"] == "Auth.ok()" and n["s:Auth_ok"]["kind"] == "method"
    assert n["s:Auth"]["meta"]["members"] == ["s:Auth_ok"]
    assert n["s:login"]["end_line"] == 19


def test_functions_are_found_in_languages_graphify_leaves_unmarked():
    """Graphify marks what can be called in most languages, but not in Rust, shell, Elixir, Julia or Zig: a repository
    written in one of them had no symbols at all, so no functions to open, search or follow calls between."""
    def plain(i, label, path, line):
        return {"id": i, "label": label, "file_type": "code", "source_file": path, "source_location": f"L{line}"}

    built = layering.build({
        "nodes": [
            file_node("lib", "src/lib.rs"), plain("limit", "LIMIT", "src/lib.rs", 1), plain("sq", "Sq", "src/lib.rs", 3),
            plain("sq_area", ".area()", "src/lib.rs", 6), plain("square", "square()", "src/lib.rs", 10),
            file_node("sh", "src/run.sh"), plain("sh_script", "run.sh script", "src/run.sh", 1), plain("go", "go()", "src/run.sh", 2),
            file_node("js", "src/a.js"), plain("js_data", "handlers()", "src/a.js", 1),
        ],
        "links": [
            link("lib", "limit", "contains"), link("lib", "sq", "contains"), link("lib", "square", "contains"),
            link("sq", "sq_area", "method"), link("sq_area", "square", "calls"), link("sh_script", "go", "calls"),
        ],
    })
    n = by_id(built)
    found = {i: (n[i]["kind"], n[i]["label"]) for i in n if n[i]["level"] == 0}
    assert found == {"s:sq": ("class", "Sq"), "s:sq_area": ("method", "Sq.area()"), "s:square": ("function", "square()"),
                     "s:go": ("function", "go()")}   # not constants, a script's own node, or a language that is marked
    assert n["s:sq"]["meta"]["members"] == ["s:sq_area"]
    assert [(e["src"], e["dst"]) for e in built["edges"] if e["level"] == 0] == [("s:sq_area", "s:square")]


def test_higher_level_arrows_come_from_real_calls(built):
    e = {(x["level"], x["src"], x["dst"]): x for x in built["edges"]}
    assert e[(0, "s:login", "s:check")]["calls"] == 1
    assert (3, "c:app", "c:app/auth") in e and (3, "c:app/auth", "c:app/store") in e
    assert (3, "c:app/store", "c:app/auth") not in e           # nothing in store calls auth
    assert e[(4, "a:app:app", "a:external")]["uses"] == 1
    assert e[(4, "a:tests", "a:app:app")]["calls"] == 1
    assert (1, "f:app/auth/service.py", "f:app/auth/service.py") not in e


def test_left_to_right_order_follows_the_calls(built):
    n = by_id(built)
    assert n["c:app"]["rank"] < n["c:app/auth"]["rank"] < n["c:app/store"]["rank"]
    assert n["s:dispatch"]["rank"] < n["s:login"]["rank"] < n["s:check"]["rank"] < n["s:get_user"]["rank"]
    assert n["s:dispatch"]["entry"] and not n["s:login"]["entry"]


def test_split_components_breaks_up_a_dominant_folder():
    dirs = {"src/a": 10, "src/b": 10, "src/c/x": 30, "src/c/y": 30}
    cut = layering.split_components(dirs, 2, 6)
    assert sorted(it["dir"] for it in cut) == ["src/a", "src/b", "src/c/x", "src/c/y"]
    many = {f"pkg/p{i}": 1 for i in range(40)}
    assert len(layering.split_components(many, 2, 8)) <= 14


def test_root_files_keep_their_own_component_when_small_folders_are_merged():
    # Seven top-level parts (six folders and the root) is one more than the map shows, so the two
    # smallest folders are merged into "other folders". Both that area and "root files" sit at ".".
    paths = ["main.py", "setup.py", "conf.py", "g/one.py", "h/one.py"]
    paths += [f"{d}/{name}.py" for d in "bcde" for name in ("one", "two", "three")]
    nodes = by_id(layering.build({"nodes": [file_node(f"n{i}", p) for i, p in enumerate(paths)], "links": []}))
    areas = [n for n in nodes.values() if n["level"] == 4 and n["kind"] == "area"]
    assert all(n["children"] > 0 for n in areas), [n["label"] for n in areas if not n["children"]]
    assert nodes["m:."]["anc"][4] == "a:app:."
    assert {nodes["m:g"]["anc"][4], nodes["m:h"]["anc"][4]} == {"a:app:*"}
    other = [n for n in nodes.values() if n["parent"] == "a:app:*"]
    assert [n["label"] for n in other] == ["… (2 folders)"]


def test_code_of_a_function_without_an_end_line_stops_at_the_next_one():
    from repo_atlas import query
    src = ("def first(a):", "    if a:", "        return 1", "", "    return 2", "", "def second():", "    pass",
           "class K:", "    def m(self):", "        x = call(", "            1,", "        )", "        return x", "    def n(self):", "        pass")
    assert query._block_end(src, 1) == 5        # stops before `def second`, skipping the blank line
    assert query._block_end(src, 10) == 14      # a method: a closing bracket at a shallower depth doesn't end it
    assert query._block_end(src, 7) == 8


def test_code_of_a_function_keeps_going_through_a_multi_line_string():
    from repo_atlas import query
    src = ("def usage():", '    text = """', "Usage: tool [options]", "", "  -h  help", '"""', "    return text", "",
           "def after():", "    return '\"\"\"'", "",
           "def sql():", "    q = '''", "SELECT 1", "'''  # it's done", "    return q", "", "X = 1")
    assert query._block_end(src, 1) == 7        # column-0 lines inside the triple-quoted string don't end it
    assert query._block_end(src, 9) == 10       # triple quotes inside an ordinary string open nothing
    assert query._block_end(src, 12) == 16      # the string closes mid-line; the next column-0 line still ends it


def test_block_end_of_classes_whose_header_takes_several_lines():
    from repo_atlas import query
    # Graphify gives a Java, C# or PHP class the line of its first annotation, and an opening brace or a C++
    # "public:" often sits at the column of the class itself: none of them ends the class
    php = ("final class User", "{", "    private $name;", "}", "", "function helper($a)", "{", "    return $a;", "}")
    assert query._block_end(php, 1) == 4
    assert query._block_end(php, 6) == 9
    java = ("@Service", '@Path({"/a", "/b"})', "@Table(", '    name = "users"', ")", "public class Svc {",
            "    int n;", "}", "", "@Entity", "class Other {", "}")
    assert query._block_end(java, 1) == 8        # stops before the next class's annotation
    assert query._block_end(java, 10) == 12
    csharp = ("[ApiController]", "public class Ctl", "    : Base", "{", "    int n;", "}", "public class Next", "{", "}")
    assert query._block_end(csharp, 1) == 6
    cpp = ("class Widget", "{", "public:", "    int size();", "private:  // state", "    int n;", "};", "int other;")
    assert query._block_end(cpp, 1) == 7
    inline = ("@Bean Foo foo() {", "    return x;", "}", "Bar bar() {", "}")
    assert query._block_end(inline, 1) == 3      # the definition is on the annotation's own line


def test_github_links_work_for_paths_with_characters_a_url_treats_specially():
    from repo_atlas import query
    repo = {"url": "https://github.com/o/r", "commit_sha": "abc"}
    sym_ = {"level": 0, "kind": "function", "path": "C#/100% done?/My File.cs", "line": 5, "end_line": 9}
    # unescaped, "#" would cut the path short and turn the rest into the page anchor
    assert query.github_url(repo, sym_) == "https://github.com/o/r/blob/abc/C%23/100%25%20done%3F/My%20File.cs#L5-L9"
    assert query.github_url(repo, {"level": 2, "kind": "module", "path": "C#/lib"}) == "https://github.com/o/r/tree/abc/C%23/lib"
    plain = {"level": 1, "kind": "file", "path": "app/[id]/+page.svelte"}
    assert query.github_url(repo, plain) == "https://github.com/o/r/blob/abc/app/%5Bid%5D/%2Bpage.svelte"
    assert query.github_url(repo, {"level": 4, "kind": "area", "path": "."}) == "https://github.com/o/r/tree/abc"


def test_top_level_code_and_constants_survive_odd_lines(monkeypatch):
    from repo_atlas import query
    src = ("import x", "(async () => {", "  await main()", "})()", 'PATTERN = r"[("', "LIMIT = 3")
    monkeypatch.setattr(query, "_source_lines", lambda rid, n: src)
    assert query.top_level("r", {"path": "a.js"}).splitlines()[0] == "import x"   # a line opening with "(" used to crash
    assert query.constants_used("r", {"path": "a.js"}, "re.match(PATTERN) and LIMIT") == ['PATTERN = r"[("', "LIMIT = 3"]


def test_top_level_code_leaves_out_what_is_inside_functions(monkeypatch):
    """Help texts and file templates are often written from column 0 inside a function, and a decorator's arguments
    can span lines. None of that is a statement of the file itself, and the function code after it is not either."""
    from repo_atlas import query
    src = ('"""Command line tool.', "", "Run it with no arguments.", '"""', "import sys", "",
           "def usage():", '    print("""Usage: tool [options]', "", "  -h  help", '""")', "    sys.exit(2)", "",
           "def write_defaults(path):", '    path.write_text("""', "TIMEOUT = 30", '""")', "    return path", "",
           "@app.get(", '    "/items",', ")", "def items():", "    return []", "",
           "TIMEOUT = 10", "app.include_router(r)")
    monkeypatch.setattr(query, "_source_lines", lambda rid, n: src)
    assert query.top_level("r", {"path": "cli.py"}).splitlines() == [
        '"""Command line tool.', "Run it with no arguments.", '"""', "import sys", "TIMEOUT = 10", "app.include_router(r)"]
    # the value written into the template is not the file's own constant
    assert query.constants_used("r", {"path": "cli.py"}, "get(url, timeout=TIMEOUT)") == ["TIMEOUT = 10"]


def test_class_code_runs_through_its_methods(tmp_path, monkeypatch):
    from repo_atlas import config, query
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    f = tmp_path / "repos" / "o__r" / "src" / "k.py"
    f.parent.mkdir(parents=True)
    f.write_text('class K:\n    """Doc."""\n    x = 1\n\n    def a(self):\n        return 1\n\n    def b(self):\n        return 2\n\ndef after():\n    pass\n')
    # the stored end line (4) stops where the first method starts; the code shown must still include the methods
    snip = query.snippet("o__r", {"level": 0, "path": "k.py", "line": 1, "end_line": 4, "kind": "class"})
    assert (snip["start"], snip["end"]) == (1, 9) and snip["text"].splitlines()[-1].strip() == "return 2"
    fn = query.snippet("o__r", {"level": 0, "path": "k.py", "line": 5, "end_line": 7, "kind": "method"})
    assert (fn["start"], fn["end"]) == (5, 7)   # anything else keeps its stored end line


def test_code_of_a_decorated_function_starts_at_its_own_decorator(tmp_path, monkeypatch):
    from repo_atlas import config, query
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    f = tmp_path / "repos" / "o__r" / "src" / "routes.py"
    f.parent.mkdir(parents=True)
    f.write_text('router = APIRouter()\n\n\n@router.get("/")\ndef read_items():\n    return []\n\n\n'
                 '@router.get(\n    "/{id}",\n    response_model=Item,\n)\ndef read_item(id):\n    return id\n'
                 '@router.delete("/{id}")\n@requires_admin\ndef delete_item(id):\n    pass\n')
    # Graphify gives the line of `def`, and a stored end line runs up to the next `def`, so the route of one
    # function used to show up at the end of the one above it and be missing from its own code
    first = query.snippet("o__r", {"level": 0, "path": "routes.py", "line": 5, "end_line": 12, "kind": "function"})
    assert (first["start"], first["end"]) == (4, 6) and first["text"].splitlines()[0] == '@router.get("/")'
    assert "{id}" not in first["text"]
    second = query.snippet("o__r", {"level": 0, "path": "routes.py", "line": 13, "end_line": 16, "kind": "function"})
    assert (second["start"], second["end"]) == (9, 14)   # a decorator written over several lines comes whole
    assert "response_model=Item" in second["text"] and "delete" not in second["text"]
    last = query.snippet("o__r", {"level": 0, "path": "routes.py", "line": 17, "end_line": None, "kind": "function"})
    assert (last["start"], last["end"]) == (15, 18)      # stacked decorators; the code above them is not taken
    assert last["text"].splitlines()[:2] == ['@router.delete("/{id}")', "@requires_admin"]


def test_code_of_a_function_runs_through_the_functions_inside_it(tmp_path, monkeypatch):
    from repo_atlas import config, query
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    src = tmp_path / "repos" / "o__r" / "src"
    src.mkdir(parents=True)

    def code(path, line, end_line, max_lines=80):
        return query.snippet("o__r", {"level": 0, "path": path, "line": line, "end_line": end_line, "kind": "function"}, max_lines)

    # a stored end line is where the next symbol starts, so these used to stop at the function defined inside them
    (src / "app.py").write_text('def create_app():\n    app = App()\n\n    @app.get("/")\n    def index():\n        return 1\n\n'
                                '    app.start()\n    return app\n\n\ndef after():\n    pass\n')
    snip = code("app.py", 1, 4)
    assert (snip["start"], snip["end"], snip["truncated"]) == (1, 9, False)
    assert snip["text"].splitlines()[-1] == "    return app"
    short = code("app.py", 1, 4, max_lines=6)
    assert (short["end"], short["truncated"]) == (6, True)   # code that is left out is said to be left out
    # an opening brace on its own line belongs to the function
    (src / "app.js").write_text("function outer()\n{\n  let x = 1;\n  function inner() { return x; }\n  return inner();\n}\n")
    assert code("app.js", 1, 3)["end"] == 6
    # a comment before the brace looks like the end of the function: never show less than up to the inner one
    (src / "odd.js").write_text("function outer()\n// why\n{\n  function inner() { return 1; }\n  return inner();\n}\n")
    assert code("odd.js", 1, 3)["end"] == 3
    # an indented symbol that comes after the function, not inside it, leaves its end alone
    (src / "late.py").write_text("def first():\n    return 1\n\nif FAST:\n    def second():\n        return 2\n")
    assert code("late.py", 1, 4)["end"] == 4


def test_a_readme_that_links_outside_the_clone_is_not_read(tmp_path, monkeypatch):
    """git checks a symlink out as a symlink, so a repository can ship README.md -> ../../../config.json, which from
    the clone's folder is the settings file holding the API key. The README's text goes to the model, so it must
    come from the clone, as the code shown and searched already does."""
    from repo_atlas import config, describe
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    src = tmp_path / "repos" / "o__r" / "src"
    (src / "docs").mkdir(parents=True)
    (tmp_path / "config.json").write_text('{"anthropic_api_key": "sk-ant-secret"}')
    (src / "README.md").symlink_to("../../../config.json")
    assert describe._readme("o__r") == ""
    (src / "README.md").unlink()
    (src / "README.md").symlink_to(tmp_path / "config.json")   # written as an absolute path, too
    (src / "README.rst").write_text("Real readme.")
    assert describe._readme("o__r") == "Real readme."           # skipped, and the next README is used
    (src / "README.md").unlink()
    (src / "docs" / "intro.md").write_text("# Intro")
    (src / "README.md").symlink_to("docs/intro.md")             # a link that stays inside the clone still works
    assert describe._readme("o__r") == "# Intro"


def test_api_on_a_stored_graph(built, tmp_path, monkeypatch):
    from repo_atlas import config, llm, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "config.json")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(llm, "models", lambda refresh=False: [])   # no model: everything else must still work
    store.init()
    store.upsert_repo("o__r", url="https://github.com/o/r", owner="o", name="r", commit_sha="abc", status="ready", stage="done")
    store.replace_graph("o__r", built["nodes"], built["edges"])
    src = tmp_path / "repos" / "o__r" / "src" / "app" / "auth"
    src.mkdir(parents=True)
    (src / "service.py").write_text("\n".join(f"line {i}" for i in range(1, 41)))

    from fastapi.testclient import TestClient
    from repo_atlas.api import app
    c = TestClient(app, base_url="http://127.0.0.1:47821")
    assert c.get("/api/health").json()["ok"] is True
    page = c.get("/")   # the page's files are always checked for a newer version (old package timestamps)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-cache"
    assert [l["count"] for l in c.get("/api/repos/o__r").json()["layers"]] == [3, 4, 4, 9, 7]
    lay = c.get("/api/repos/o__r/layers/3").json()
    assert {n["id"] for n in lay["nodes"]} == {"c:app", "c:app/auth", "c:app/store", "c:tests:tests"}
    assert any(l["source"] == "c:app/auth" and l["target"] == "c:app/store" for l in lay["links"])

    f = c.get("/api/repos/o__r/focus", params={"node": "c:app/auth"}).json()
    rows = {r["level"]: {i["id"]: i["relation"] for i in r["items"]} for r in f["levels"]}
    assert rows[4] == {"a:app:app": "ancestor"}
    assert rows[3] == {"c:app": "caller", "c:tests:tests": "caller", "c:app/auth": "self", "c:app/store": "callee"}
    assert rows[0]["s:login"] == "descendant" and rows[0]["s:dispatch"] == "caller" and rows[0]["s:get_user"] == "callee"
    shown = {i for r in rows.values() for i in r}
    assert all(l["source"] in shown and l["target"] in shown for l in f["links"])
    assert {"source": "c:app/auth", "target": "m:app/auth", "kind": "contains", "level": 2} in f["links"]

    d = c.get("/api/repos/o__r/node", params={"node": "s:login"}).json()
    assert d["url"] == "https://github.com/o/r/blob/abc/app/auth/service.py#L5-L19"
    assert d["snippet"]["text"].splitlines()[0] == "line 5" and d["snippet"]["end"] == 19
    assert [x["id"] for x in d["calls"]] == ["s:check"] and {x["id"] for x in d["called_by"]} == {"s:dispatch", "s:test_login"}

    top = c.get("/api/repos/o__r/branch", params={"rel": "inside"}).json()
    assert top["node"] is None and top["total"] == 3 and top["items"][0]["id"] == "a:app:app"
    assert top["items"][0]["counts"]["inside"] > 0
    calls = c.get("/api/repos/o__r/branch", params={"rel": "calls", "node": "s:login"}).json()
    assert [i["id"] for i in calls["items"]] == ["s:check"] and calls["items"][0]["counts"] == {"inside": 0, "calls": 1, "callers": 1}
    callers = c.get("/api/repos/o__r/branch", params={"rel": "callers", "node": "s:login", "limit": 1}).json()
    assert callers["total"] == 2 and len(callers["items"]) == 1
    # a part whose only child repeats its name is stepped through: component app/auth -> folder auth -> its files
    inside = c.get("/api/repos/o__r/branch", params={"rel": "inside", "node": "c:app/auth"}).json()
    assert {i["id"] for i in inside["items"]} == {"f:app/auth/hash.py", "f:app/auth/routes.py", "f:app/auth/service.py", "f:app/auth/tokens.py"}
    tests_area = next(i for i in top["items"] if i["id"] == "a:tests")
    assert tests_area["counts"]["inside"] == 1   # tests -> tests -> tests -> test_auth.py
    assert [i["id"] for i in c.get("/api/repos/o__r/branch", params={"rel": "inside", "node": "a:tests"}).json()["items"]] == ["f:tests/test_auth.py"]
    store_comp = c.get("/api/repos/o__r/branch", params={"rel": "inside", "node": "a:app:app"}).json()
    assert {i["id"] for i in store_comp["items"]} == {"c:app", "c:app/auth", "c:app/store"}   # three children: nothing to step through
    assert c.get("/api/repos/o__r/branch", params={"rel": "calls"}).status_code == 404
    assert c.get("/api/repos/o__r/branch", params={"rel": "sideways", "node": "s:login"}).status_code == 422

    hits = c.get("/api/repos/o__r/search", params={"q": "check password"}).json()
    assert hits[0]["id"] == "s:check"
    a = c.post("/api/repos/o__r/ask", json={"question": "login", "node": "c:app/auth", "stream": False}).json()
    assert a["model"] is None and a["sources"][0]["id"] == "c:app/auth" and a["answer"]
    assert c.get("/api/repos/nope/focus", params={"node": "x"}).status_code == 404
    assert c.get("/api/repos/o__r/focus", params={"node": "missing"}).status_code == 404
    assert c.post("/api/repos", json={"url": "https://example.com/x/y"}).status_code == 422


def test_search_falls_back_to_words_when_the_query_cannot_be_embedded(built, tmp_path, monkeypatch):
    import httpx
    import numpy as np
    from repo_atlas import config, llm, retrieve, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "config.json")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(retrieve, "_cache", {})
    monkeypatch.setattr(llm, "models", lambda refresh=False: [])   # no chat model: the question returns its sources
    store.init()
    store.upsert_repo("o__v", url="https://github.com/o/v", owner="o", name="v", status="ready", stage="done")
    store.replace_graph("o__v", built["nodes"], built["edges"])
    one = np.ones(4, dtype=np.float32) / 2   # the repository was indexed with a 4-number embedding model
    store.save_vecs("o__v", [(n["id"], one.tobytes()) for n in store.all_nodes("o__v")])

    def stopped(texts):
        raise httpx.ConnectError("connection refused")
    for embed in (stopped, lambda texts: [[0.1] * 8]):   # Ollama went away / the embedding model changed since then
        monkeypatch.setattr(llm, "embed", embed)
        assert retrieve.search("o__v", "check password")[0]["id"] == "s:check"
        events = list(retrieve.ask("o__v", "check password"))
        assert events[0]["type"] == "sources" and events[-1]["type"] == "done"


def test_a_repository_is_still_ready_when_its_code_cannot_be_embedded(tmp_path, monkeypatch):
    import httpx
    from repo_atlas import config, llm, retrieve, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "config.json")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(retrieve, "_cache", {})
    monkeypatch.setattr(llm, "models", lambda refresh=False: [])
    monkeypatch.setattr(ingest, "clone", lambda owner, name, dest: "abc")
    monkeypatch.setattr(ingest, "run_graphify", lambda src, out: GRAPH)

    def stopped(texts):
        raise httpx.ConnectError("connection refused")
    for embed in (stopped, lambda texts: [[0.1] * 4]):   # Ollama stopped mid-read / it answered for fewer texts
        monkeypatch.setattr(llm, "embed", embed)
        rid = ingest.ingest("o/e", refresh=True)
        r = store.repo(rid)
        assert r["status"] == "ready" and r["error"] is None and r["stats"]["indexed"] == 0
        assert retrieve.search(rid, "check password")[0]["id"] == "s:check"   # search by words still works


def test_reading_a_repository_again_keeps_it_when_the_commit_is_unchanged(tmp_path, monkeypatch):
    from repo_atlas import config, llm, retrieve, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "config.json")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(retrieve, "_cache", {})
    monkeypatch.setattr(config, "DEFAULT_LANG", "en")
    monkeypatch.setattr(llm, "models", lambda refresh=False: [])
    monkeypatch.setattr(ingest, "clone", lambda owner, name, dest: "abc")
    built = []
    monkeypatch.setattr(ingest, "run_graphify", lambda src, out: built.append(1) or GRAPH)
    from fastapi.testclient import TestClient
    from repo_atlas.api import app
    c = TestClient(app, base_url="http://127.0.0.1:47821")

    def read(**kw):   # the way the screens do it: queued in the background
        r = c.post("/api/repos", json={"url": "https://github.com/o/k", **kw})
        assert r.status_code == 202
        ingest._jobs["o__k"].join(timeout=30)
        assert store.repo("o__k")["status"] == "ready"
        return len(built)

    assert read() == 1
    assert read() == 1                 # same commit: the stored map is kept, nothing is parsed or described again
    assert read(refresh=True) == 2     # a refresh rebuilds
    assert read(lang="ko") == 3        # so does asking for names in another language
    # the screens name no language: the repository keeps the one it was read in, instead of being rebuilt in the default
    assert read() == 3 and store.repo("o__k")["lang"] == "ko"
    assert read(refresh=True) == 4 and store.repo("o__k")["lang"] == "ko"


def test_reading_a_repository_again_adds_what_a_model_connected_since_can_write(tmp_path, monkeypatch):
    """A model is optional, so a repository is often read before one is connected. Pasting its URL again once one is
    connected must write its names, descriptions and embeddings, even on an unchanged commit, and nothing more."""
    import json
    import re
    from repo_atlas import config, llm, retrieve, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "config.json")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(retrieve, "_cache", {})
    monkeypatch.setattr(config, "DEFAULT_LANG", "en")
    monkeypatch.setattr(config, "EMBED_MODEL", "nomic-embed-text-v2-moe")
    monkeypatch.setattr(llm, "models", lambda refresh=False: [])
    monkeypatch.setattr(ingest, "clone", lambda owner, name, dest: "abc")
    built, asked, embedded = [], [], []
    monkeypatch.setattr(ingest, "run_graphify", lambda src, out: built.append(1) or GRAPH)

    def chat(messages, **kw):
        asked.append(1)
        keys = re.findall(r"^\[(p\d+)\]", messages[-1]["content"], re.M)
        return json.dumps({k: {"title": f"Part {k}", "summary": "What this part does."} for k in keys})

    def embed(texts):   # like llm.embed: nothing without an embedding model
        if not llm.embed_model():
            return None
        embedded.extend(texts)
        return [[1.0, 0.0, 0.0, 0.0]] * len(texts)
    monkeypatch.setattr(llm, "chat", chat)
    monkeypatch.setattr(llm, "embed", embed)
    from fastapi.testclient import TestClient
    from repo_atlas.api import app
    c = TestClient(app, base_url="http://127.0.0.1:47821")

    def read():   # the way the screens do it: queued in the background
        assert c.post("/api/repos", json={"url": "https://github.com/o/m"}).status_code == 202
        ingest._jobs["o__m"].join(timeout=30)
        r = store.repo("o__m")
        assert r["status"] == "ready" and r["error"] is None
        return r["stats"]

    stats = read()
    assert stats["described"] == 0 and stats["indexed"] == 0 and not asked   # no model yet: folder names, words only
    assert store.node("o__m", "c:app/auth")["title"] is None

    monkeypatch.setattr(llm, "models", lambda refresh=False: ["qwen2.5-coder:7b", "nomic-embed-text-v2-moe:latest"])
    ingest.ingest("o/m", with_model=False)   # the command line's --no-model still leaves the model out
    assert not asked and not embedded

    stats = read()                           # a model is connected now: the same URL again
    assert stats["described"] > 0 and stats["indexed"] > 0
    assert store.node("o__m", "c:app/auth")["title"].startswith("Part ")
    assert any("Part " in t for t in embedded)   # embedded after naming, so search finds the new names too
    assert len(built) == 1                       # the commit is unchanged: the code was not parsed again

    calls = (len(asked), len(embedded))
    read()                                   # once they are written, nothing is asked or embedded again
    assert (len(asked), len(embedded)) == calls and len(built) == 1


def test_reading_a_repository_in_another_language_drops_the_old_names_and_descriptions(tmp_path, monkeypatch):
    from repo_atlas import config, describe, llm, retrieve, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "config.json")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(retrieve, "_cache", {})
    monkeypatch.setattr(llm, "models", lambda refresh=False: [])
    monkeypatch.setattr(ingest, "run_graphify", lambda src, out: GRAPH)
    monkeypatch.setattr(ingest, "clone", lambda owner, name, dest: "abc")

    def read(lang, **kw):
        rid = ingest.ingest("o/l", lang=lang, **kw)
        return {n["id"]: n for n in store.all_nodes(rid)}

    nodes = read("en")
    fid = next(i for i, n in nodes.items() if n["level"] == 1)
    store.set_text("o__l", fid, summary="Checks the password.")    # an English description written on demand
    assert read("en", refresh=True)[fid]["summary"] == "Checks the password."   # a rebuild keeps it

    def offline(owner, name, dest):
        raise RuntimeError("could not resolve host")
    monkeypatch.setattr(ingest, "clone", offline)
    with pytest.raises(RuntimeError):
        read("ko")                                    # a read in Korean that fails before anything is rebuilt
    assert store.repo("o__l")["lang"] == "en"          # still says what language the stored text is in
    monkeypatch.setattr(ingest, "clone", lambda owner, name, dest: "abc")

    nodes = read("ko")
    assert store.repo("o__l")["lang"] == "ko"
    assert nodes[fid]["summary"] is None               # not served as if it were Korean
    assert nodes["a:external"]["title"] == describe.EXT_TEXT["ko"][0]
    assert describe.explain("o__l", fid, "ko")["summary"] != "Checks the password."


def test_a_repository_is_not_deleted_while_it_is_being_read(tmp_path, monkeypatch):
    import threading
    from repo_atlas import config, llm, retrieve, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "config.json")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(retrieve, "_cache", {})
    monkeypatch.setattr(llm, "models", lambda refresh=False: [])
    cloning, go = threading.Event(), threading.Event()

    def slow_clone(owner, name, dest):
        cloning.set()
        assert go.wait(timeout=30)
        dest.mkdir(parents=True, exist_ok=True)
        return "abc"
    monkeypatch.setattr(ingest, "clone", slow_clone)
    monkeypatch.setattr(ingest, "run_graphify", lambda src, out: GRAPH)
    from fastapi.testclient import TestClient
    from repo_atlas.api import app
    c = TestClient(app, base_url="http://127.0.0.1:47821")

    assert c.post("/api/repos", json={"url": "https://github.com/o/d"}).status_code == 202
    assert cloning.wait(timeout=30)
    try:
        r = c.delete("/api/repos/o__d")
    finally:
        go.set()
        ingest._jobs["o__d"].join(timeout=30)
    assert r.status_code == 409
    # the read ends normally, instead of writing the repository back with no URL or name
    repo = store.repo("o__d")
    assert repo["status"] == "ready" and repo["url"] == "https://github.com/o/d" and repo["owner"] == "o"
    assert c.delete("/api/repos/o__d").status_code == 204   # once it has finished it can be deleted
    assert store.repo("o__d") is None and not (tmp_path / "repos" / "o__d").exists()


def test_command_line_ask_does_not_call_the_model_for_a_repository_it_cannot_answer_from(built, tmp_path, monkeypatch, capsys):
    from repo_atlas import __main__ as cli
    from repo_atlas import config, llm, retrieve, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "config.json")
    monkeypatch.setattr(retrieve, "_cache", {})
    calls = []
    monkeypatch.setattr(llm, "pick_chat_model", lambda: "some-model")   # a model is connected, and may cost money
    monkeypatch.setattr(llm, "chat", lambda messages, **kw: calls.append("chat") or "{}")
    monkeypatch.setattr(llm, "chat_stream", lambda messages, **kw: calls.append("stream") or iter(["An answer [1]."]))
    monkeypatch.setattr(llm, "embed", lambda texts: None)
    store.init()
    store.upsert_repo("o__q", url="https://github.com/o/q", owner="o", name="q", status="ready", stage="done")
    store.replace_graph("o__q", built["nodes"], built["edges"])
    store.upsert_repo("o__w", url="https://github.com/o/w", owner="o", name="w", status="error", stage="clone",
                      error="could not resolve host")

    for argv in (["ask", "o/q", "Where is the password checked?"],              # the URL form instead of the id
                 ["ask", "o__w", "Where is the password checked?"],             # a read that failed: nothing stored
                 ["ask", "o__q", "Where is it checked?", "--node", "s:nope"]):  # an item that isn't in it
        assert cli.main(argv) == 1
        assert calls == []
    assert "o__q" in capsys.readouterr().err   # says which ids there are

    assert cli.main(["ask", "o__q", "Where is the password checked?"]) == 0
    assert calls == ["chat", "stream"]


def test_command_line_ingest_says_what_went_wrong_instead_of_a_traceback(tmp_path, monkeypatch, capsys):
    from repo_atlas import __main__ as cli
    from repo_atlas import config, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "config.json")

    assert cli.main(["ingest", "not a url"]) == 1   # something that is not a repository address
    assert "not a GitHub repository URL" in capsys.readouterr().err
    assert store.repos() == []

    def no_such_repository(owner, name, dest):
        raise RuntimeError("fatal: repository 'https://github.com/o/typo.git/' not found")
    monkeypatch.setattr(ingest, "clone", no_such_repository)
    assert cli.main(["ingest", "o/typo"]) == 1      # a mistyped name: git cannot download it
    err = capsys.readouterr().err
    assert "o/typo" in err and "not found" in err
    assert store.repo("o__typo")["status"] == "error"   # and the app shows the same reason


def test_a_read_cut_off_by_stopping_the_app_can_be_retried_after_a_restart(built, tmp_path, monkeypatch):
    from repo_atlas import config, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(ingest, "_jobs", {})
    store.init()
    # what a stopped app leaves behind: the row still says "working", and no thread is reading it any more
    store.upsert_repo("o__cut", url="https://github.com/o/cut", owner="o", name="cut", status="working", stage="graph")
    store.upsert_repo("o__ok", url="https://github.com/o/ok", owner="o", name="ok", status="ready", stage="done")
    store.replace_graph("o__ok", built["nodes"], built["edges"])
    store.upsert_repo("o__bad", url="https://github.com/o/bad", owner="o", name="bad", status="error", stage="clone",
                      error="could not resolve host")

    assert ingest.recover() == 1
    cut = store.repo("o__cut")
    # an error is the state the home screen offers Retry and Delete for; "working" only shows progress
    assert cut["status"] == "error" and "Retry" in cut["error"]
    assert "not found" not in cut["error"]   # the screen reads those words as "no such repository"
    assert cut["stage"] == "graph" and cut["url"] == "https://github.com/o/cut"
    assert store.repo("o__ok")["status"] == "ready" and store.count_at("o__ok", 1)
    assert store.repo("o__bad")["error"] == "could not resolve host"
    assert ingest.recover() == 0   # nothing left to mark


def test_a_damaged_clone_is_downloaded_again_instead_of_failing_forever(tmp_path, monkeypatch):
    """git killed partway (the download timing out, a forced quit, power loss) leaves lock files or half a clone
    behind. Updating that copy then fails every time, so Retry could never work."""
    import shutil
    import subprocess

    def git(*args, cwd):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t", *args], cwd=cwd, check=True, capture_output=True)

    origin = tmp_path / "origin"
    origin.mkdir()
    git("init", "-q", cwd=origin)

    def commit(text):
        (origin / "a.py").write_text(text)
        git("add", "a.py", cwd=origin)
        git("commit", "-qm", text, cwd=origin)

    # a local folder stands in for GitHub, so nothing goes over the network
    run = subprocess.run

    def local(cmd, *args, **kwargs):
        cmd = [str(origin) if a == "https://github.com/o/w.git" else a.replace("file.allow=never", "file.allow=always")
               for a in cmd]
        return run(cmd, *args, **kwargs)

    monkeypatch.setattr(ingest.subprocess, "run", local)
    commit("one = 1")
    # the data folder sits inside another repository, as it does when a home folder is kept in git
    home = tmp_path / "home"
    home.mkdir()
    git("init", "-q", cwd=home)
    (home / "notes.txt").write_text("committed")
    git("add", "notes.txt", cwd=home)
    git("commit", "-qm", "notes", cwd=home)
    (home / "notes.txt").write_text("not committed yet")
    dest = home / "repos" / "o__w" / "src"
    ingest.clone("o", "w", dest)

    commit("two = 2")
    (dest / ".git" / "index.lock").touch()
    ingest.clone("o", "w", dest)
    assert (dest / "a.py").read_text() == "two = 2"

    shutil.rmtree(dest / ".git")
    (dest / ".git").mkdir()   # a .git that git does not recognise: it would look in the folders above instead
    ingest.clone("o", "w", dest)
    assert (dest / "a.py").read_text() == "two = 2"
    assert (home / "notes.txt").read_text() == "not committed yet"

    origin.rename(tmp_path / "unreachable")   # with no connection, the copy already there is left as it was
    with pytest.raises(RuntimeError):
        ingest.clone("o", "w", dest)
    assert (dest / "a.py").read_text() == "two = 2"
    assert sorted(p.name for p in dest.parent.iterdir()) == ["src"]


# another running copy of the app: starts a read and stays in the middle of it until it is stopped
OTHER_COPY = """
import sys
from repo_atlas import ingest

def clone(owner, name, dest):
    print("reading", flush=True)
    sys.stdin.read()

ingest.clone = clone
ingest.ingest("o/busy")
"""


def test_a_read_running_in_another_copy_of_the_app_is_left_alone(tmp_path, monkeypatch):
    """Starting the app a second time (it takes the next free port), or a command-line ingest, shares the data folder
    with a copy that may be in the middle of a read. That read must not be called stopped, deleted or started again."""
    import os
    import subprocess
    import sys
    from repo_atlas import config, ingest, store
    monkeypatch.setattr(config, "DATA", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "atlas.db")
    monkeypatch.setattr(config, "REPOS", tmp_path / "repos")
    monkeypatch.setattr(ingest, "_jobs", {})
    monkeypatch.setattr(ingest, "clone", lambda *a: pytest.fail("a second read was started"))
    other = subprocess.Popen([sys.executable, "-c", OTHER_COPY], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             text=True, env={**os.environ, "ATLAS_DATA": str(tmp_path)})
    try:
        assert other.stdout.readline().strip() == "reading"
        assert ingest.recover() == 0
        assert ingest.start("o/busy") == "o__busy" and "o__busy" not in ingest._jobs
        with pytest.raises(RuntimeError, match="already being read"):
            ingest.ingest("o/busy")
        assert ingest.forget("o__busy") is False
        row = store.repo("o__busy")
        assert (row["status"], row["stage"], row["error"]) == ("working", "clone", None)
    finally:
        other.kill()
        other.wait(timeout=30)
    assert ingest.recover() == 1     # that copy is gone now, so the read really was cut off
    assert store.repo("o__busy")["status"] == "error"
