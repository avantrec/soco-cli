from soco_cli.macros import load_macros, substitute_variables


def test_substitute_variables_quotes_spaces_and_logs_to_callable():
    lines = []
    out = substitute_variables("%1 volume %2", ("Living Room", "30"), log=lines.append)
    assert out == '"Living Room" volume 30'
    assert any("Parameter variables used" in line for line in lines)


def test_load_macros_missing_file_returns_false_and_keeps_generic(tmp_path):
    macros = {}
    assert load_macros(macros, str(tmp_path / "nope.txt"), log=lambda s: None) is False
    assert macros["__"] == "%1 %2 %3 %4 %5 %6 %7 %8 %9 %10 %11 %12"


def test_load_macros_parses_file(tmp_path):
    f = tmp_path / "m.txt"
    f.write_text("# c\n\nv = Kitchen volume %1\nbad line\n")
    macros = {}
    assert load_macros(macros, str(f), log=lambda s: None) is True
    assert macros["v"] == "Kitchen volume %1"


def test_http_api_reexports_shared_names():
    from soco_cli import async_ops, http_api, macros

    assert http_api.ActiveAsyncOps is async_ops.ActiveAsyncOps
    assert http_api._substitute_variables(
        "a %1", ("b",)
    ) == macros.substitute_variables("a %1", ("b",))
