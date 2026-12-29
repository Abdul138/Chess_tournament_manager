# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

Early-stage FastAPI backend for running chess tournaments. The models, repositories, services and `app/config.py` are implemented and tested; `app/main.py` only has a `/health` endpoint. The routes in `app/routes/` are still empty placeholders that show where the code is meant to go.

## Commands

Uses Python 3.14 with a local `.venv` (dependencies are pinned in `requirements.txt`). No linter or formatter is configured.

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --reload            # run dev server
.venv/bin/pytest                                   # run all tests
.venv/bin/pytest tests/test_health.py::test_health_returns_ok   # single test
```

`pyproject.toml` sets `pythonpath = ["."]` so tests can `import app`. `app/` has no top-level `__init__.py`.

The test client dependency is `httpx2` (not `httpx`) on purpose: Starlette 1.7's `TestClient` imports `httpx2` first.

The user is learning backend development: explain changes in beginner-friendly terms, work in small steps, and don't invent requirements. Ask if a design detail is missing.

## Architecture

The layers are routes → services → repositories → models:

- `app/routes/`: FastAPI routers (`auth`, `tournaments`, `games`). These must be included in `app/main.py`.
- `app/services/`: business logic. `auth_service` (password hashing with the built-in `hashlib.scrypt`, stored as `scrypt$n$r$p$salt$hash`; and HS256 JWTs built with `hmac`/`hashlib`, no PyJWT: `create_access_token(user_id, role)` makes a token valid for 1 day with no refresh tokens, `decode_access_token(token)` returns the payload `{sub, role, iat, exp}` or raises `ValueError`; decided in #21), `tournament_service` (lifecycle, registration, withdrawal and pairing each round into games), `pairing` (round-robin and Swiss pairing; `swiss_pairings` ranks by points, then rating, then registration order, pairs top half v bottom half within score groups with the lowest of an odd group dropping down to play the top of the next, never allows rematches (raises `ValueError` if impossible), gives the bye to the lowest-ranked player without one, and gives white to whoever has had fewer whites, then whoever had black last, then alternates by board; decided in #29. `TournamentService` reads ratings through a `UserRepository`, its third constructor argument), and `standings` (a pure `calculate_standings` function: win 1, draw ½, loss 0, bye 1; tie-breaks head-to-head, then Sonneborn-Berger, then wins; still-tied players share a rank; withdrawn players are left out; decided in #20). `TournamentService.get_standings` loads the games and calls `calculate_standings`. `total_points(games)` in `standings` is the one place the scoring rule lives; `swiss_pairings` uses it too.
- `app/config.py`: `DATA_DIR`, and settings read from the environment first, then from `.env` in the project root (own parser, no python-dotenv; decided in #21). `get_jwt_secret()` raises `RuntimeError` if `JWT_SECRET` is missing, and `app/main.py`'s lifespan calls it, so the app refuses to start without it. Tests set `JWT_SECRET` with `monkeypatch.setenv`; `with TestClient(app)` runs the startup check, plain `TestClient(app)` does not.
- `app/repositories/`: persistence over flat JSON files in `data/` (`users.json`, `tournaments.json`, `games.json`), with shared logic in `base.py` (`load_all`, `save_all`, `get_by_id`, `get_by_id_or_raise` (raises the `_not_found` error instead of returning `None`; `TournamentService` uses it to look up tournaments and games), `add`, and the protected helpers `_add_all` (checks the new ids and appends them with a single write; `add` and `GameRepository.add_many` call it, while `UserRepository.add` keeps its own copy because it also checks the username), `_replace`, which `TournamentRepository.update` and `GameRepository.update` call, and `_delete`, which `TournamentRepository.delete` calls; `get_by_id_or_raise`, `_replace` and `_delete` all raise the same `no <model> with id ...` `ValueError` from `_not_found`. `UserRepository` has no `update`, and only tournaments can be deleted). There is no database. `BaseRepository.add` (and `GameRepository.add_many`) refuse an id that is already taken, raising `ValueError` and saving nothing; `UserRepository` compares usernames case-insensitively in `get_by_username` and refuses a taken username in `add`, but stores it with its capitalization unchanged (decided in #22).
- `app/models/`: Pydantic v2 models, re-exported from `app/models/__init__.py`. `app/models/game.py` also holds `PlayableResult` / `PLAYABLE_RESULTS` (`1-0`, `0-1`, `1/2-1/2`), the one place the list of played-game results lives: `Game.result`, `TournamentService.record_result` and `standings.RESULT_POINTS` (checked by a test) all use it (#54). Likewise `app/models/tournament.py` holds `TournamentFormat` (`round_robin`, `swiss`), used by `Tournament.format` and `TournamentService.create_tournament` (#56).

Domain rules encoded in the models:
- `User.role` is `player` or `organizer` (no admin). `rating` defaults to 1000 and must be ≥ 0. Rating groups (e.g. 500–800) are planned for later.
- `Tournament.format` is `round_robin` or `swiss`. `TournamentStatus` moves through `draft → registration_open → in_progress → finished`, and it can also be `cancelled`. Players who withdraw are tracked in `withdrawn_ids`, separately from `player_ids` (`active_player_ids` gives the ones still playing). Withdrawing is only allowed while the tournament is `registration_open`, so `withdrawn_ids` never changes once the tournament is in progress (decided in #7 and #13, enforced by `TournamentService.withdraw_player`). Withdrawn players don't count towards `max_players` and can register again while registration is open.
- In `Game`, a bye has `black_id=None` and `result="bye"`. A validator enforces that the two always go together, and that `white_id != black_id`. `result=None` means the game hasn't been played yet. `TournamentService.record_result` enters `1-0`, `0-1` or `1/2-1/2` while the tournament is `in_progress`, for any paired round; calling it again corrects the result, and forfeits use `1-0`/`0-1` (decided in #17). Each round is driven by the organizer: `pair_current_round` → `record_result` → `advance_round` (only adds 1 to `current_round`, once every game of the round has a result; never pairs or finishes). After the last round, `finish_tournament` sets `finished` (decided in #18). Nothing advances automatically. `cancel_tournament` works from `draft`, `registration_open` or `in_progress` (not `finished`), keeps existing games as a record, and is final. `delete_tournament` permanently removes a tournament, but only while it is a `draft`; after that, cancel instead (decided in #19). Rating snapshot fields will be added once rating calculation exists.
- `Tournament.max_players` ≥ 2. `num_rounds` is required for Swiss and rejected for round robin. Use the `total_rounds` property for the round count: round robin derives it from the active (not withdrawn) player count (n−1 if even, n if odd because of byes, 0 if fewer than 2 players). `Game.round` ≥ 1.
