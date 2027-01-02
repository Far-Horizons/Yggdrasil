import dataclasses
import datetime
import importlib
import pytest
from Skuld.SkuldPipeline import PIPELINE_FILE, STEPS, load_plan, write_template


def plan(tmp_path, text, known="www.example.com\n"):
    folder = tmp_path / "acme"
    folder.mkdir(exist_ok=True)
    if known is not None:
        (folder / "known.txt").write_text(known)
    (folder / PIPELINE_FILE).write_text(text)
    return load_plan(folder)


def one(steps='["huginn"]', every='"6h"', more=""):
    return f"[pipelines.check]\nevery = {every}\nsteps = {steps}\n{more}"


def test_a_whole_file(tmp_path):
    read = plan(tmp_path, '''known = "known.txt"
[pipelines.check]
every = "30m"
steps = ["huginn", "charon"]
[pipelines.full]
every = "7d"
steps = ["proteus", "charon"]
priority = 2
[pipelines.full.proteus]
resolver_rate = 1000
''')
    assert (read.target, read.known, list(read.pipelines)) == ("acme", tmp_path / "acme" / "known.txt", ["check", "full"])
    check, full = read.pipelines.values()
    assert (check.every, check.steps, check.priority, check.settings) == (datetime.timedelta(minutes=30), ("huginn", "charon"), 0, {})
    assert (full.every, full.priority, full.settings) == (datetime.timedelta(days=7), 2, {"proteus": {"resolver_rate": 1000}})


def test_without_pipelines_there_are_the_default_three(tmp_path):
    read = plan(tmp_path, "", known=None)
    assert {name: (p.steps, p.every) for name, p in read.pipelines.items()} == {
        "check": (("huginn", "charon", "argus"), datetime.timedelta(hours=6)),
        "collect": (("vor", "huginn", "charon", "muninn", "kuebiko", "eidolon", "seshat", "argus"), datetime.timedelta(days=1)), "full": (("proteus", "charon", "muninn", "kuebiko", "eidolon", "seshat", "argus"), datetime.timedelta(days=7))}
    assert read.known is None       # the usual file may be missing; one that is named may not


def test_the_template_reads_as_the_defaults(tmp_path):
    (tmp_path / "acme").mkdir()
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / PIPELINE_FILE).write_text("")
    write_template(tmp_path / "acme")
    assert load_plan(tmp_path / "acme").pipelines == load_plan(tmp_path / "plain").pipelines


def test_the_template_overwrites_nothing(tmp_path):
    (tmp_path / "known.txt").write_text("mine.example.com\n")
    write_template(tmp_path)
    assert (tmp_path / "known.txt").read_text() == "mine.example.com\n"
    with pytest.raises(ValueError, match="already exists"):
        write_template(tmp_path)


def test_a_target_without_the_file_isnt_scanned_and_says_how_to_change_that(tmp_path):
    (tmp_path / "acme").mkdir()
    with pytest.raises(ValueError, match="skuld add acme"):
        load_plan(tmp_path / "acme")


@pytest.mark.parametrize("text, message", [
    ("known = ", "isn't valid TOML"),
    ('knwon = "x"', "unknown: knwon; known here: known, pipelines"),
    ("known = 5", "needs to be a file name"),
    ('known = "nope.txt"', "nope.txt doesn't exist"),
    ("pipelines = 3", "at least one section"),
    ("[pipelines]", "at least one section"),
    ("[pipelines]\ncheck = 3", "needs to be a section"),
    ("[pipelines.Check]", "lower-case"),
    (one(more="evry = 1"), "unknown: pipelines.check.evry"),
    ('[pipelines.check]\nsteps = ["huginn"]', "pipelines.check.every is missing"),
    ('[pipelines.check]\nevery = "6h"', "pipelines.check.steps is missing"),
    (one(more='priority = "high"'), "whole number"),
    (one(more="priority = true"), "whole number"),
    (one(every='"0h"'), "a time like"),
    (one(every='"6 hours"'), "a time like"),
    (one(every="6"), "a time like"),
    (one(steps="[]"), "at least one step"),
    (one(steps='"huginn"'), "at least one step"),
    (one(steps='["hugin"]'), "doesn't know: \\['hugin'\\]"),
    (one(steps='["huginn", "huginn"]'), "a step twice"),
    (one(steps='["charon", "huginn"]'), "charon reads what huginn makes, so it has to come after it"),
    (one(steps='["huginn", "argus", "charon"]'), "argus compares what the other steps found, so it has to come after charon"),
    (one(steps='["muninn", "huginn"]'), "muninn reads what huginn makes, so it has to come after it"),
    (one(steps='["huginn", "argus", "muninn"]'), "argus compares what the other steps found, so it has to come after muninn"),
    (one(steps='["huginn", "kuebiko"]'), "kuebiko reads what muninn makes, so that has to be in it as well, before kuebiko"),
    (one(steps='["kuebiko"]'), "kuebiko reads what muninn makes, so that has to be in it as well"),
    (one(steps='["kuebiko", "muninn"]'), "kuebiko reads what muninn makes, so it has to come after it"),
    (one(steps='["huginn", "seshat", "muninn", "eidolon"]'), "seshat reads the pages that muninn and eidolon gets, so it has to come after that"),
    (one(steps='["huginn", "seshat", "charon"]'), "seshat reads the pages that charon gets"),
    (one(steps='["huginn", "argus", "seshat"]'), "argus compares what the other steps found, so it has to come after seshat"),
    (one(steps='["seshat"]', more='[pipelines.check.seshat]\nmark = true'), "mark can't be set here"),
    (one(steps='["huginn", "vor"]'), "vor finds names that huginn works with, so it has to come before it"),
    (one(steps='["proteus", "vor", "charon"]'), "vor finds names that proteus works with, so it has to come before it"),
    (one(steps='["vor"]', more='[pipelines.check.vor]\nnames_path = "x"'), "names_path can't be set here"),
    (one(steps='["proteus"]', more='[pipelines.check.proteus]\nwords_path = "x"'), "words_path can't be set here"),
    (one(more='[pipelines.check.huginn]\ncopies_path = "x"'), "copies_path can't be set here"),
    (one(more="[pipelines.check.proteus]\nresolver_rate = 5"), "a step this pipeline doesn't have"),
    (one(more="huginn = 5"), "needs to be a section with huginn's settings"),
    (one(more='[pipelines.check.huginn]\nscope = ["example.org"]'), "scope can't be set here"),
    (one(more='[pipelines.check.huginn]\nresolved_path = "x"'), "resolved_path can't be set here"),
])
def test_every_mistake_is_found_when_the_file_is_read(tmp_path, text, message):
    with pytest.raises(ValueError, match=message) as error:
        plan(tmp_path, text)
    assert PIPELINE_FILE in str(error.value)


def test_charon_alone_is_fine_it_reads_what_the_store_knows(tmp_path):
    assert plan(tmp_path, one(steps='["charon"]')).pipelines["check"].steps == ("charon",)


@pytest.mark.parametrize("steps", ['["vor"]', '["vor", "proteus", "charon"]', '["vor", "huginn", "charon", "argus"]', '["charon", "vor"]'])
def test_vor_can_go_anywhere_before_what_uses_its_names(tmp_path, steps):
    assert "vor" in plan(tmp_path, one(steps=steps)).pipelines["check"].steps


@pytest.mark.parametrize("every", ["9999999999d", "367d", "99999999h"])
def test_a_time_no_calendar_has_is_a_mistake_in_that_file(tmp_path, every):
    # it stopped the whole queue, of every target
    with pytest.raises(ValueError, match="too long: at most 366d"):
        plan(tmp_path, f'[pipelines.check]\nevery = "{every}"\nsteps = ["huginn"]\n')
    assert plan(tmp_path, '[pipelines.check]\nevery = "366d"\nsteps = ["huginn"]\n').pipelines["check"].every.days == 366


def test_every_step_that_checks_the_network_has_the_setting_for_it():
    # Skuld turns it off along with its own check, and an unknown setting is a mistake that ends the step
    for step in STEPS.values():
        config = importlib.import_module(f"{step.module}.{step.module}Config")
        names = {field.name for one in vars(config).values() if dataclasses.is_dataclass(one) for field in dataclasses.fields(one)} | set(getattr(config, "RESOLVER_SETTINGS", ()))
        assert ("network_check" in names) == step.checks_network, step.module


def test_a_pipeline_cant_turn_resolving_off(tmp_path):
    # Proteus then writes no results, so every run was a crash
    with pytest.raises(ValueError, match="resolve can't be set here"):
        plan(tmp_path, '[pipelines.full]\nevery = "7d"\nsteps = ["proteus"]\n[pipelines.full.proteus]\nresolve = false\n')
