"""Tests for safe JSON storage (issue #60): one lock per file, and safe writes.

The thread tests start many threads at (almost) the same moment with a
Barrier, the way several web requests could arrive at once, and check that
nothing was lost. Without the lock, some of these saves go missing.
"""

import json
import os
import stat
import threading

import pytest

from app.models import Tournament, User
from app.repositories import base
from app.repositories.tournament_repository import TournamentRepository
from app.repositories.user_repository import UserRepository

THREADS = 8
PER_THREAD = 25


def run_at_once(work, threads=THREADS):
    """Run work(thread_number) in several threads that all start together."""
    barrier = threading.Barrier(threads)
    errors = []

    def start(number):
        barrier.wait()  # every thread waits here, then they all go at once
        try:
            work(number)
        except Exception as error:  # noqa: BLE001 - collected and checked below
            errors.append(error)

    workers = [threading.Thread(target=start, args=(n,)) for n in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert errors == []


def make_user(user_id):
    return User(id=user_id, username=user_id, password_hash="not-a-real-hash", role="player")


def make_tournament(tournament_id):
    return Tournament(id=tournament_id, name="Club", organizer_id="o1", format="round_robin", max_players=8)


# ---------- The lock ----------

def test_repositories_for_the_same_file_share_one_lock(tmp_path):
    # The routes make a new repository for every request, so the lock must
    # belong to the file, not to the object.
    first = UserRepository(tmp_path / "users.json")
    second = UserRepository(tmp_path / "sub" / ".." / "users.json")

    assert first._lock is second._lock


def test_different_files_have_different_locks(tmp_path):
    users = UserRepository(tmp_path / "users.json")
    tournaments = TournamentRepository(tmp_path / "tournaments.json")

    assert users._lock is not tournaments._lock


def test_sign_ups_at_the_same_moment_are_all_saved(tmp_path):
    path = tmp_path / "users.json"

    def sign_up(number):
        repo = UserRepository(path)  # a new object each time, like each request
        for index in range(PER_THREAD):
            repo.add(make_user(f"user_{number}_{index}"))

    run_at_once(sign_up)

    assert len(UserRepository(path).load_all()) == THREADS * PER_THREAD


def test_the_same_username_at_the_same_moment_is_saved_once(tmp_path):
    path = tmp_path / "users.json"
    outcomes = []

    def sign_up(number):
        user = make_user(f"id{number}").model_copy(update={"username": "Magnus"})
        try:
            UserRepository(path).add(user)
            outcomes.append("saved")
        except ValueError:
            outcomes.append("taken")

    run_at_once(sign_up)

    assert outcomes.count("saved") == 1
    assert [user.username for user in UserRepository(path).load_all()] == ["Magnus"]


def test_updates_to_different_tournaments_at_the_same_moment_are_all_kept(tmp_path):
    path = tmp_path / "tournaments.json"
    TournamentRepository(path).save_all([make_tournament(f"t{n}") for n in range(THREADS)])

    def rename(number):
        repo = TournamentRepository(path)
        for index in range(PER_THREAD):
            tournament = repo.get_by_id(f"t{number}")
            repo.update(tournament.model_copy(update={"name": f"Club {number} v{index}"}))

    run_at_once(rename)

    names = {t.id: t.name for t in TournamentRepository(path).load_all()}
    assert names == {f"t{n}": f"Club {n} v{PER_THREAD - 1}" for n in range(THREADS)}


def test_creating_the_file_at_the_same_moment_as_a_save_loses_nothing(tmp_path):
    # load_all creates a missing file; it must not overwrite a user that
    # another thread saved in the meantime.
    for attempt in range(20):
        path = tmp_path / f"users{attempt}.json"

        def work(number):
            repo = UserRepository(path)
            if number % 2:
                repo.load_all()
            else:
                repo.add(make_user(f"u{number}"))

        run_at_once(work)
        assert len(UserRepository(path).load_all()) == THREADS // 2


# ---------- Safe writes ----------

def test_save_leaves_no_temporary_files(user_repo, tmp_path):
    user_repo.save_all([make_user("u1")])
    user_repo.save_all([make_user("u2")])

    assert [p.name for p in tmp_path.iterdir()] == ["users.json"]
    assert json.loads((tmp_path / "users.json").read_text(encoding="utf-8"))[0]["id"] == "u2"


def test_a_failed_write_keeps_the_old_file(user_repo, tmp_path, monkeypatch):
    user_repo.save_all([make_user("u1")])
    before = (tmp_path / "users.json").read_text(encoding="utf-8")

    def crash(*args):
        raise OSError("disk full")  # as if the server crashed before the swap

    monkeypatch.setattr(base.os, "replace", crash)
    with pytest.raises(OSError, match="disk full"):
        user_repo.add(make_user("u2"))

    # The old file is untouched and the half-done temporary file is gone.
    assert (tmp_path / "users.json").read_text(encoding="utf-8") == before
    assert [p.name for p in tmp_path.iterdir()] == ["users.json"]


def test_saving_keeps_the_file_permissions(user_repo, tmp_path):
    if os.name == "nt":
        pytest.skip("Windows doesn't use Unix file permissions")
    path = tmp_path / "users.json"
    user_repo.save_all([])
    path.chmod(0o640)

    user_repo.save_all([make_user("u1")])

    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_a_new_file_gets_the_usual_permissions(user_repo, tmp_path):
    if os.name == "nt":
        pytest.skip("Windows doesn't use Unix file permissions")

    user_repo.save_all([])

    assert stat.S_IMODE((tmp_path / "users.json").stat().st_mode) == 0o666 & ~base._UMASK


def test_replace_is_retried_while_windows_says_the_file_is_in_use(user_repo, tmp_path, monkeypatch):
    real_replace = os.replace
    calls = []

    def busy_twice(source, target):
        calls.append(target)
        if len(calls) <= 2:
            raise PermissionError("file in use")
        real_replace(source, target)

    monkeypatch.setattr(base.os, "replace", busy_twice)
    monkeypatch.setattr(base, "_REPLACE_WAIT_SECONDS", 0)

    user_repo.save_all([make_user("u1")])

    assert len(calls) == 3
    assert [user.id for user in user_repo.load_all()] == ["u1"]


def test_replace_gives_up_if_the_file_stays_in_use(user_repo, tmp_path, monkeypatch):
    def always_busy(source, target):
        raise PermissionError("file in use")

    monkeypatch.setattr(base.os, "replace", always_busy)
    monkeypatch.setattr(base, "_REPLACE_WAIT_SECONDS", 0)

    with pytest.raises(PermissionError):
        user_repo.save_all([make_user("u1")])
    assert [p.name for p in tmp_path.iterdir()] == []  # no temporary file left behind


# ---------- Example files (#60, part 2) ----------

def test_example_path_sits_next_to_the_data_file(tmp_path):
    assert UserRepository(tmp_path / "users.json").example_path == tmp_path / "users.example.json"
    assert TournamentRepository(tmp_path / "t.json").example_path == tmp_path / "t.example.json"


def test_a_missing_data_file_is_created_from_its_example(tmp_path):
    example = [make_user("demo").model_dump(mode="json")]
    (tmp_path / "users.example.json").write_text(json.dumps(example), encoding="utf-8")
    repo = UserRepository(tmp_path / "users.json")

    assert [user.id for user in repo.load_all()] == ["demo"]
    assert json.loads((tmp_path / "users.json").read_text(encoding="utf-8")) == example


def test_changes_go_to_the_data_file_never_the_example(tmp_path):
    example_text = json.dumps([make_user("demo").model_dump(mode="json")])
    (tmp_path / "users.example.json").write_text(example_text, encoding="utf-8")
    repo = UserRepository(tmp_path / "users.json")

    repo.add(make_user("new"))

    assert [user.id for user in repo.load_all()] == ["demo", "new"]
    assert (tmp_path / "users.example.json").read_text(encoding="utf-8") == example_text


def test_an_existing_data_file_is_not_replaced_by_the_example(tmp_path):
    (tmp_path / "users.example.json").write_text(
        json.dumps([make_user("demo").model_dump(mode="json")]), encoding="utf-8"
    )
    repo = UserRepository(tmp_path / "users.json")
    repo.save_all([])

    assert repo.load_all() == []


def test_without_an_example_a_missing_file_starts_empty(tmp_path):
    assert UserRepository(tmp_path / "users.json").load_all() == []
    assert (tmp_path / "users.json").read_text(encoding="utf-8") == "[]"


@pytest.mark.parametrize("name", ["users", "tournaments", "games"])
def test_the_committed_example_files_load(name, tmp_path):
    # Every real data file is made from one of these, so they must be valid.
    from app.config import DATA_DIR
    from app.repositories.game_repository import GameRepository

    repos = {"users": UserRepository, "tournaments": TournamentRepository, "games": GameRepository}
    example = DATA_DIR / f"{name}.example.json"
    assert example.is_file()
    (tmp_path / f"{name}.example.json").write_text(example.read_text(encoding="utf-8"), encoding="utf-8")

    repos[name](tmp_path / f"{name}.json").load_all()  # raises if an entry isn't valid


@pytest.mark.parametrize("broken", ["", "{not json", '{"a": 1}'])
def test_a_broken_example_is_refused_and_not_copied(tmp_path, broken):
    (tmp_path / "users.example.json").write_text(broken, encoding="utf-8")

    with pytest.raises(ValueError, match="users.example.json"):
        UserRepository(tmp_path / "users.json").load_all()
    assert not (tmp_path / "users.json").exists()  # fixing the example is enough
