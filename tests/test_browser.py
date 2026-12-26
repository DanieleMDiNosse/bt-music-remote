"""Tests for Textual-independent catalogue browser navigation."""
from ytmusic_connect.browser import BrowserNavigator, BrowserState, BrowserViewType
from ytmusic_connect.ytmusic import MusicItem, MusicItemType


def _state(kind: BrowserViewType, title: str, count: int = 2) -> BrowserState:
    return BrowserState(
        kind=kind,
        title=title,
        items=[MusicItem(MusicItemType.SONG, f"{title} {index}", video_id=f"id{index:09d}") for index in range(count)],
    )


def test_open_child_then_back_restores_the_exact_previous_search_state() -> None:
    search = _state(BrowserViewType.SEARCH, "Radiohead")
    search.selected_index = 1
    navigator = BrowserNavigator(search)
    album = _state(BrowserViewType.ALBUM, "In Rainbows")

    navigator.open_child(album)

    assert navigator.current_state is album
    assert navigator.back() is True
    assert navigator.current_state is search
    assert navigator.current_state.selected_index == 1
    assert navigator.history == []


def test_nested_navigation_backtracks_one_state_at_a_time() -> None:
    home = _state(BrowserViewType.HOME, "Home")
    artist = _state(BrowserViewType.ARTIST, "Radiohead")
    album = _state(BrowserViewType.ALBUM, "In Rainbows")
    navigator = BrowserNavigator(home)

    navigator.open_child(artist)
    navigator.open_child(album)

    assert navigator.back() is True
    assert navigator.current_state is artist
    assert navigator.back() is True
    assert navigator.current_state is home
    assert navigator.back() is False


def test_empty_state_has_no_selection_and_populated_state_clamps_selection() -> None:
    empty = BrowserState(BrowserViewType.SEARCH, "Empty", [])
    populated = _state(BrowserViewType.SEARCH, "Results", count=2)
    populated.selected_index = 99

    assert empty.selected_item is None
    assert populated.selected_item is not None
    assert populated.selected_item.title == "Results 1"
