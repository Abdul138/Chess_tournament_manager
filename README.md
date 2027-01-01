# Chess Tournament Manager

A backend API for running chess tournaments (round-robin and Swiss), built with FastAPI, Pydantic and pytest using the Repository Pattern. Data is stored in JSON files in `data/`. Only the example files (`data/*.example.json`, with demo users) are in Git: the real `users.json`, `tournaments.json` and `games.json` are created from them the first time the app needs them, and are gitignored, so accounts you create while testing stay on your computer. To start over with the demo data, delete the real files. Organizers are set by hand: change a user's `role` to `organizer` in your local `data/users.json` (it appears once the app has run, e.g. after the first sign-up or login).

This is a learning project and is still in progress.

## Clone

```sh
git clone https://github.com/Abdul138/Chess_tournament_manager.git
cd Chess_tournament_manager
```

## Setup

Requires Python 3.14.

Linux / macOS:

```sh
python -m venv .venv
source .venv/bin/activate        # fish: source .venv/bin/activate.fish
pip install -r requirements.txt
```

Windows (PowerShell):

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

If PowerShell says running scripts is disabled, allow it for your user once with `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`, then activate again.

Once the virtual environment is active, the commands below are the same on every system.

## Create the `.env` file

The app signs login tokens with a secret key, `JWT_SECRET`, and refuses to start without it. Keep it in a file named `.env` in the project root. `.env` is gitignored, so the secret is never committed. Generate a random secret and save it:

```sh
python -c "import secrets; open('.env', 'w').write('JWT_SECRET=' + secrets.token_hex(32) + '\n')"
```

An environment variable called `JWT_SECRET` overrides the value in `.env`. The secret is read once, when the server starts, so after changing it (for example because it leaked), restart the server. `--reload` restarts when code changes, not when `.env` changes. The tests don't need `.env`: they use their own test secret.

## Run the application

```sh
uvicorn app.main:app --reload
```

Then open http://127.0.0.1:8000/health, or http://127.0.0.1:8000/docs for the interactive API docs.

## Run the tests

```sh
pytest                                              # all tests
pytest tests/test_health.py                         # one file
pytest tests/test_health.py::test_health_returns_ok # one test
```
