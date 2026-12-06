import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[1] / "app/scripts/plexkodijellyfinsync.py"
spec = importlib.util.spec_from_file_location("pkjsync_movie_test", SOURCE)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

HD_FOLDER = "movies/Crouching Tiger Hidden Dragon (2000) {tmdb-146}"
FOUR_K_FOLDER = "4k/Crouching Tiger Hidden Dragon (2000) {tmdb-146}"
OLD_HD = HD_FOLDER + "/old-1080p.mp4"
NEW_HD = HD_FOLDER + "/new-1080p.mkv"
NEW_4K = FOUR_K_FOLDER + "/new-2160p.mkv"
OLD_STATE = {"kodi": {"idFile": 10, "media_type": "movie", "resume": 50,
                      "status": "in_progress"}}


def current(path, platform, key):
    return {path: {"platform": platform, "media_type": "movie", "rel_path": path,
                   "ratingKey" if platform == "plex" else
                   "idFile" if platform == "kodi" else "id": key,
                   "resume": 60, "duration": 600, "playcount": 0,
                   "title": "Crouching Tiger"}}


class MovieMigrationTests(unittest.TestCase):
    def test_same_folder_rename_migrates_snapshot_ignoring_trailer(self):
        state = sync.migrate_movie_paths({OLD_HD: OLD_STATE},
                                         current(NEW_HD, "plex", 20),
                                         {HD_FOLDER + "/trailer.mp4": {"media_type": "movie"},
                                          HD_FOLDER + "/Movie Trailer.mp4": {"media_type": "movie"}})
        self.assertEqual(state, {NEW_HD: OLD_STATE})

    def test_hd_state_does_not_migrate_to_4k(self):
        state = sync.migrate_movie_paths({OLD_HD: OLD_STATE},
                                         current(NEW_4K, "kodi", 30))
        self.assertEqual(state, {OLD_HD: OLD_STATE})

    def test_ambiguous_same_folder_files_are_not_guessed(self):
        items = current(NEW_HD, "plex", 20)
        items[HD_FOLDER + "/other.mkv"] = {"media_type": "movie"}
        self.assertEqual(sync.migrate_movie_paths({OLD_HD: OLD_STATE}, items),
                         {OLD_HD: OLD_STATE})

    def test_kodi_folder_lookup_excludes_trailer_and_uses_exact_folder(self):
        class Cursor:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def execute(self, query, args): self.params = args
            def fetchall(self):
                return [{"strFilename": "trailer.mp4"},
                        {"strFilename": "new-1080p.mkv"}]
        cursor = Cursor()
        db = SimpleNamespace(cursor=lambda: cursor)
        paths = sync.kodi_movie_paths_in_folder(db, "nfs://server/media", HD_FOLDER)
        self.assertEqual(paths, {NEW_HD})
        self.assertEqual(cursor.params, ("nfs://server/media/" + HD_FOLDER + "/",))

    def test_saved_movie_uses_unique_kodi_folder_file_without_resume_feed(self):
        with patch.object(sync, "kodi_movie_paths_in_folder", return_value={NEW_HD}) as lookup:
            state = sync.migrate_movie_paths({OLD_HD: OLD_STATE}, {}, {}, {},
                                             kodi_db=object(), kodi_media_root="nfs://server/media")
        self.assertEqual(state, {NEW_HD: OLD_STATE})
        lookup.assert_called_once()

    def test_stale_hd_does_not_stop_distinct_4k_sync(self):
        with patch.object(sync, "load_sync_state", return_value={OLD_HD: OLD_STATE}):
            actions, state = sync.sync_logic(
                current(NEW_4K, "plex", 31),
                current(NEW_4K, "kodi", 32),
                current(NEW_4K, "jellyfin", "33"),
                None, None, None)
        self.assertIn(OLD_HD, state)
        self.assertIn(NEW_4K, state)
        self.assertTrue(any(action["item_id"] == 32 for action in actions))

    def test_same_folder_replacement_continues_sync_with_new_path(self):
        previous = {
            name: {"media_type": "movie", "resume": 50, "status": "in_progress",
                   "ratingKey" if name == "plex" else
                   "idFile" if name == "kodi" else "id": key}
            for name, key in (("plex", 11), ("kodi", 12), ("jellyfin", "13"))
        }
        recovered = {"plex": current(NEW_HD, "plex", 21)[NEW_HD],
                     "jellyfin": current(NEW_HD, "jellyfin", "23")[NEW_HD]}
        with patch.object(sync, "load_sync_state", return_value={OLD_HD: previous}), \
             patch.object(sync, "fetch_previous_item",
                          side_effect=lambda platform, *args, **kwargs: recovered[platform]):
            actions, state = sync.sync_logic({}, current(NEW_HD, "kodi", 22), {},
                                             object(), None, object())
        self.assertNotIn(OLD_HD, state)
        self.assertIn(NEW_HD, state)
        self.assertEqual(state[NEW_HD]["kodi"]["idFile"], 22)
        self.assertTrue(any(action["item_id"] == 22 for action in actions))

    def test_jellyfin_old_id_rebinds_only_at_expected_path(self):
        sync.JELLYFIN_MEDIA_ROOT = "/data/media"
        jellyfin = SimpleNamespace(server="http://jellyfin", user_id="user", token="token")
        response = SimpleNamespace(raise_for_status=lambda: None,
                                   json=lambda: {"Id": "old", "Path": "/data/media/other.mkv"})
        new_item = current(NEW_HD, "jellyfin", "new")[NEW_HD]
        with patch.object(sync.requests, "get", return_value=response), \
             patch.object(sync, "fetch_items", return_value={NEW_HD: new_item}):
            result = sync.fetch_previous_item("jellyfin", NEW_HD,
                                              {"jellyfin": {"id": "old"}}, jellyfin=jellyfin)
        self.assertEqual(result["id"], "new")


if __name__ == "__main__":
    unittest.main()
