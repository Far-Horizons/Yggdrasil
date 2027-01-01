from Modgud.ModgudServers import together


def test_names_that_share_an_address_are_one_server_also_by_way_of_a_third():
    who = together({"a": ("1", "2"), "b": ("3",), "c": ("2", "4"), "d": ("4",)})
    assert who == {"a": {"1", "2", "4"}, "b": {"3"}, "c": {"1", "2", "4"}, "d": {"1", "2", "4"}}


def test_two_servers_become_one_when_a_later_name_is_on_both():
    assert set(together({"a": ("1",), "b": ("2",), "c": ("1", "2")}).values()) == {frozenset({"1", "2"})}


def test_a_name_without_an_address_stands_for_itself():
    assert together({"a": (), "b": (), "1": ("1",)}) == {"a": {"a"}, "b": {"b"}, "1": {"1"}} and together({}) == {}
