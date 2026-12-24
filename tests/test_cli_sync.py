from click.testing import CliRunner

from bt_music_remote.cli import main


def test_import_command_shows_delta_titles_ids_and_warnings(tmp_path):
    source = tmp_path / "YouTube and YouTube Music"
    songs = source / "music (library and uploads)" / "music library songs.csv"
    playlists = source / "playlists" / "playlists.csv"
    songs.parent.mkdir(parents=True)
    playlists.parent.mkdir()
    header = "Video ID,Song Title,Album Title,Artist Name 1\n"
    songs.write_text(header + "albumTrack1,One,A,B\n")
    playlists.write_text("Playlist ID,Playlist title (original),Playlist video order,Playlist visibility\n"
                         "P1,Mix,Manual,Public\n")
    args = ["import-takeout", str(source), "--output", str(tmp_path / "library.sqlite")]
    runner = CliRunner()
    assert runner.invoke(main, args).exit_code == 0
    songs.write_text(header + "albumTrack2,Two,A,B\nbad,Skip,A,B\n")
    result = runner.invoke(main, args)
    assert result.exit_code == 0, result.output
    assert "1 added, 1 removed, 0 updated" in result.output
    assert "+ Two [albumTrack2]" in result.output and "- One [albumTrack1]" in result.output
    assert "Mix videos.csv" in result.output and "invalid video IDs" in result.output
    assert "No changes" in runner.invoke(main, args).output
