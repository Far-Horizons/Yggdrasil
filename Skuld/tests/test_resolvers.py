import asyncio
from Skuld import SkuldResolvers
from Skuld.SkuldConfig import SkuldConfig
from Skuld.SkuldResolvers import ResolverList

# What a good list is, and when it is old, is Huginn's (Huginn/tests/test_resolver_list.py)


def make(tmp_path, answer=(0, "", ""), **settings):
    calls = []

    async def command(module, *arguments, patience):
        calls.append((module, *arguments))
        return answer
    return ResolverList(SkuldConfig(db_path=tmp_path / "s.db", resolvers_path=tmp_path / "resolvers.txt", **settings), command), calls


def test_huginn_is_told_where_the_list_is_and_how_old_it_may_be(tmp_path):
    resolvers, calls = make(tmp_path, (0, "new resolver list: 600 resolvers (600 new, 0 gone)\n", ""), resolvers_days=3)
    assert asyncio.run(resolvers.refresh()) == (True, "new resolver list: 600 resolvers (600 new, 0 gone)") and not resolvers.there
    assert calls == [("Huginn", "update", "--older-than", "3", "--resolvers-path", str(tmp_path / "resolvers.txt"))]
    (tmp_path / "resolvers.txt").write_text("")
    assert resolvers.there


def test_a_list_in_the_modules_own_config_wins(tmp_path, world, monkeypatch):
    plan, (resolvers, _) = world.target(), make(tmp_path)
    assert resolvers.takers(plan.pipelines["full"]) == ["proteus"] and resolvers.takers(plan.pipelines["check"]) == ["huginn"]
    assert resolvers.given_to(plan.pipelines["check"]).settings["huginn"] == {"resolvers_path": str(resolvers.path)}
    monkeypatch.setattr(SkuldResolvers, "own_settings", lambda step: {"resolvers_path": "mine.txt"} if step.module == "Huginn" else {})
    assert resolvers.takers(plan.pipelines["full"]) == ["proteus"] and resolvers.takers(plan.pipelines["check"]) == []
    assert resolvers.given_to(plan.pipelines["check"]).settings == {}
