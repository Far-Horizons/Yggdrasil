import pytest
from common.exit_codes import WrongInput, require_files, settings_or_exit, usage_error


def test_the_codes_are_all_different():
    from common import exit_codes as codes
    values = [codes.DONE, codes.CRASH, codes.USAGE, codes.STALLED, codes.NETWORK, codes.STOPPED]
    assert values == [0, 1, 2, 3, 4, 130]


@pytest.mark.parametrize("error", [ValueError("scope is required"), TypeError("unexpected keyword argument 'x'"), FileNotFoundError("no c.json"), WrongInput("w")])
def test_wrong_settings_are_one_line_and_code_2(capsys, error):
    def build():
        raise error
    with pytest.raises(SystemExit) as exit_info:
        settings_or_exit("huginn", build)
    assert exit_info.value.code == 2 and capsys.readouterr().err == f"huginn: error: {error}\n"


def test_good_settings_come_back():
    assert settings_or_exit("huginn", lambda: "config") == "config"


def test_a_bug_while_building_settings_is_still_a_crash():
    with pytest.raises(ZeroDivisionError):
        settings_or_exit("huginn", lambda: 1 / 0)


def test_missing_input_files(tmp_path, capsys):
    (tmp_path / "there.txt").write_text("")
    require_files("charon", tmp_path / "there.txt", None)
    with pytest.raises(SystemExit) as exit_info:
        require_files("charon", tmp_path / "there.txt", tmp_path / "gone.txt")
    assert exit_info.value.code == 2 and "gone.txt doesn't exist" in capsys.readouterr().err


def test_an_error_can_quote_a_file_without_doing_anything_to_the_terminal(capsys):
    with pytest.raises(SystemExit):
        usage_error("huginn", "no \x1b[2Jname\n  second line")
    assert capsys.readouterr().err == "huginn: error: no [2Jname\n  second line\n"
