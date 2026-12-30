"""Tournament service: the business rules for a tournament's lifecycle.

The service sits between the routes (not built yet) and the repository:

    routes  ->  services  ->  repositories  ->  models

It knows nothing about HTTP. When an action isn't allowed (for example
registering after the tournament has started), it raises ValueError with a
message saying why. The routes will turn that into an HTTP error later.

Permission checks (is this user an organizer?) are left to the routes and
auth layer, as decided in issue #8.

Lifecycle covered so far:

    draft  ->  registration_open  ->  in_progress  ->  finished
      |               |                  |
      +---------------+------------------+-->  cancelled

The organizer can also cancel a tournament at any point before it is
finished (cancel_tournament). Cancelling is final. A draft made by mistake
can instead be deleted completely (delete_tournament).

Players can register and withdraw only while registration is open.

Once a tournament is in progress, each round goes like this, with every step
started by the organizer (decided in issues #14 and #18):

    pair_current_round  ->  record_result (once per game)  ->  advance_round

After the last round's results are in, the organizer calls finish_tournament
instead of advance_round. A Swiss tournament can also be finished early if
the next round can't be paired without a rematch (#35). Nothing happens
automatically: entering the last result doesn't advance, and advancing
doesn't pair the next round.
"""

from uuid import uuid4

from app.models import PLAYABLE_RESULTS, Game, Tournament, TournamentFormat, TournamentStatus
from app.repositories.game_repository import GameRepository
from app.repositories.tournament_repository import TournamentRepository
from app.repositories.user_repository import UserRepository
from app.services.pairing import NoValidPairingError, round_robin_pairings, swiss_pairings
from app.services.standings import Standing, calculate_standings

MIN_PLAYERS_TO_START = 2


def max_swiss_rounds(player_count: int) -> int:
    """The most rounds a Swiss tournament may have for this many players.

    Swiss never allows rematches (#29), so with too many rounds for the
    number of players, a round can become impossible to pair. Measured with
    random results, that happened in about 1 of 5 small tournaments when the
    rounds were close to the player count, and never at about half of it.
    So the limit is half the players, rounded down (decided in #35).
    """
    return player_count // 2


# The results an organizer can enter for a played game are PLAYABLE_RESULTS,
# defined next to the Game model (issue #54). "bye" is not one of them: byes
# get their result automatically when the round is paired. A forfeit (a
# player didn't show up) is entered as a win for the other player, "1-0" or
# "0-1" (decided in issue #17).


class TournamentService:
    def __init__(
        self,
        repository: TournamentRepository | None = None,
        game_repository: GameRepository | None = None,
        user_repository: UserRepository | None = None,
    ) -> None:
        # self.repository is the tournament repository; self.game_repository
        # stores the games; self.user_repository is only read, for the
        # players' ratings (Swiss pairing). Tests pass in repositories that
        # write to a temporary folder. Without them, the real
        # data/tournaments.json, data/games.json and data/users.json are used.
        self.repository = repository or TournamentRepository()
        self.game_repository = game_repository or GameRepository()
        self.user_repository = user_repository or UserRepository()

    # ---------- Helpers ----------

    def get_tournament(self, tournament_id: str) -> Tournament:
        """Return the tournament, or raise ValueError if it doesn't exist."""
        return self.repository.get_by_id_or_raise(tournament_id)

    @staticmethod
    def _require_status(tournament: Tournament, expected: TournamentStatus, action: str) -> None:
        """Raise ValueError unless the tournament is in the expected status.

        action is a few words for the error message, e.g. "register" gives
        "cannot register: tournament is 'draft', it must be 'registration_open'".
        """
        if tournament.status != expected:
            raise ValueError(
                f"cannot {action}: tournament is {tournament.status.value!r}, "
                f"it must be {expected.value!r}"
            )

    def _get_tournament_in_status(
        self, tournament_id: str, expected: TournamentStatus, action: str
    ) -> Tournament:
        """Load the tournament and check its status: get_tournament, then _require_status.

        Most actions start this way. Raises ValueError if the tournament
        doesn't exist, or if it isn't in the expected status.
        """
        tournament = self.get_tournament(tournament_id)
        self._require_status(tournament, expected, action)
        return tournament

    def _require_current_round_complete(self, tournament: Tournament, action: str) -> None:
        """Raise ValueError unless the current round is paired and every game has a result.

        Byes already have result "bye", so they count as complete.
        """
        round_number = tournament.current_round
        games = self.game_repository.list_by_tournament(tournament.id, round=round_number)
        if not games:
            raise ValueError(f"cannot {action}: round {round_number} has not been paired yet")
        missing = sum(1 for game in games if game.result is None)
        if missing:
            raise ValueError(
                f"cannot {action}: {missing} game(s) in round {round_number} have no result yet"
            )

    # ---------- Queries ----------

    def get_standings(self, tournament_id: str) -> list[Standing]:
        """Return the tournament's standings, best first (see standings.py for the rules).

        Only active players appear: withdrawn players are left out (decided in
        issue #20). Games without a result yet are ignored, so this can be
        called at any point, not only after the tournament has finished.

        Raises ValueError if the tournament doesn't exist.
        """
        tournament = self.get_tournament(tournament_id)
        games = self.game_repository.list_by_tournament(tournament.id)
        return calculate_standings(tournament.active_player_ids, games)

    # ---------- Actions ----------

    def create_tournament(
        self,
        name: str,
        organizer_id: str,
        format: TournamentFormat,
        max_players: int,
        num_rounds: int | None = None,
    ) -> Tournament:
        """Create and save a new tournament. It starts as a draft.

        The Tournament model checks the details (e.g. Swiss needs num_rounds).
        If they're invalid, Pydantic raises ValidationError, which is a kind
        of ValueError.

        Swiss may have at most max_swiss_rounds(max_players) rounds, otherwise
        ValueError (decided in #35). start_tournament checks again with the
        real number of players.
        """
        tournament = Tournament(
            id=uuid4().hex,  # a random, unique id like "3f2b9c..."
            name=name,
            organizer_id=organizer_id,
            format=format,
            max_players=max_players,
            num_rounds=num_rounds,
        )
        # Checked after the model, so the model's own checks (e.g. at least 2
        # players, whole numbers) come first and give their usual messages.
        if tournament.format == "swiss":
            limit = max_swiss_rounds(tournament.max_players)
            if tournament.num_rounds > limit:
                raise ValueError(
                    f"a Swiss tournament for {tournament.max_players} players can have at most "
                    f"{limit} rounds (got {tournament.num_rounds})"
                )
        self.repository.add(tournament)
        return tournament

    def open_registration(self, tournament_id: str) -> Tournament:
        """Move a draft tournament to registration_open."""
        tournament = self._get_tournament_in_status(
            tournament_id, TournamentStatus.DRAFT, "open registration"
        )

        tournament.status = TournamentStatus.REGISTRATION_OPEN
        self.repository.update(tournament)
        return tournament

    def register_player(self, tournament_id: str, player_id: str) -> Tournament:
        """Add a player to a tournament whose registration is open.

        A player who withdrew can register again while registration is open:
        they are taken out of withdrawn_ids, and their id is not added to
        player_ids a second time (decided in issue #13). That means they keep
        their original place in player_ids, rather than moving to the end.

        Raises ValueError if registration isn't open, the player is already
        registered and still active (not withdrawn), or the tournament is full. Only active (not withdrawn)
        players count towards max_players.
        """
        tournament = self._get_tournament_in_status(
            tournament_id, TournamentStatus.REGISTRATION_OPEN, "register"
        )
        if player_id in tournament.active_player_ids:
            raise ValueError(f"player {player_id!r} is already registered")
        if len(tournament.active_player_ids) >= tournament.max_players:
            raise ValueError(f"tournament is full ({tournament.max_players} players)")

        if player_id in tournament.withdrawn_ids:
            # Coming back after withdrawing: their id is still in player_ids.
            tournament.withdrawn_ids.remove(player_id)
        else:
            tournament.player_ids.append(player_id)
        self.repository.update(tournament)
        return tournament

    def withdraw_player(self, tournament_id: str, player_id: str) -> Tournament:
        """Withdraw a registered player while registration is still open.

        The player's id stays in player_ids and is added to withdrawn_ids.
        Withdrawing is only allowed in registration_open, so withdrawn_ids
        can never change once round 1 has started (decided in issues #7 and #13).

        Raises ValueError if registration isn't open, the player isn't
        registered, or the player has already withdrawn.
        """
        tournament = self._get_tournament_in_status(
            tournament_id, TournamentStatus.REGISTRATION_OPEN, "withdraw"
        )
        if player_id not in tournament.player_ids:
            raise ValueError(f"player {player_id!r} is not registered")
        if player_id in tournament.withdrawn_ids:
            raise ValueError(f"player {player_id!r} has already withdrawn")

        tournament.withdrawn_ids.append(player_id)
        self.repository.update(tournament)
        return tournament

    def start_tournament(self, tournament_id: str) -> Tournament:
        """Move a tournament from registration_open to in_progress, at round 1.

        Needs at least MIN_PLAYERS_TO_START active (not withdrawn) players.
        This doesn't create any games: the organizer pairs round 1 separately
        with pair_current_round (decided in issue #14).

        A Swiss tournament may not fill all its places, so its rounds are
        checked again here against the players who actually registered: at
        most max_swiss_rounds(active players), otherwise ValueError (decided
        in #35). The organizer can then wait for more players or cancel.
        """
        tournament = self._get_tournament_in_status(
            tournament_id, TournamentStatus.REGISTRATION_OPEN, "start"
        )
        player_count = len(tournament.active_player_ids)
        if player_count < MIN_PLAYERS_TO_START:
            raise ValueError(f"need at least {MIN_PLAYERS_TO_START} players to start")
        if tournament.format == "swiss" and tournament.num_rounds > max_swiss_rounds(player_count):
            raise ValueError(
                f"cannot start: {tournament.num_rounds} Swiss rounds need at least "
                f"{2 * tournament.num_rounds} players, but only {player_count} registered"
            )

        tournament.status = TournamentStatus.IN_PROGRESS
        tournament.current_round = 1
        self.repository.update(tournament)
        return tournament

    def pair_current_round(self, tournament_id: str) -> list[Game]:
        """Create and save the games for the tournament's current round.

        Round robin uses round_robin_pairings. Swiss uses swiss_pairings,
        which looks at the results of the earlier rounds and the players'
        ratings (loaded from the user repository).

        Each pair becomes one Game with no result yet. A bye is saved as
        black_id=None and result="bye", as the Game model requires. Returns
        the new games in board order.

        Raises ValueError if the tournament isn't in progress, the current
        round already has games (pairing twice would create duplicate
        games), or (Swiss only) a player isn't a known user or no valid
        pairing exists.
        """
        tournament = self._get_tournament_in_status(
            tournament_id, TournamentStatus.IN_PROGRESS, "pair round"
        )
        round_number = tournament.current_round
        if self.game_repository.list_by_tournament(tournament.id, round=round_number):
            raise ValueError(f"round {round_number} has already been paired")

        if tournament.format == "swiss":
            pairs = self._swiss_pairs(tournament)
        else:
            # round_robin_pairings leaves out withdrawn players itself.
            pairs = round_robin_pairings(
                tournament.player_ids, round_number, tournament.withdrawn_ids
            )
        games = [
            Game(
                id=uuid4().hex,
                tournament_id=tournament.id,
                round=round_number,
                white_id=white_id,
                black_id=black_id,
                result="bye" if black_id is None else None,
            )
            for white_id, black_id in pairs
        ]
        # One write for the whole round, so it can't end up half-saved.
        self.game_repository.add_many(games)
        return games

    def _swiss_pairs(self, tournament: Tournament) -> list[tuple[str, str | None]]:
        """Load what swiss_pairings needs (ratings and earlier games) and call it."""
        # Read users.json once, not once per player.
        all_ratings = {user.id: user.rating for user in self.user_repository.load_all()}
        ratings = {}
        for player_id in tournament.active_player_ids:
            if player_id not in all_ratings:
                raise ValueError(f"cannot pair round: no user with id {player_id!r}")
            ratings[player_id] = all_ratings[player_id]
        games = self.game_repository.list_by_tournament(tournament.id)
        return swiss_pairings(tournament.active_player_ids, ratings, games)

    def record_result(self, game_id: str, result: str) -> Game:
        """Enter (or correct) the result of a game and save it.

        result must be "1-0" (white won), "0-1" (black won) or "1/2-1/2"
        (draw). Decided in issue #17:
        - A result can be changed: calling this again on the same game
          replaces the old result (e.g. the organizer typed the wrong one).
        - Results can be entered for any round that has been paired, not
          only the current one.
        - Forfeits use "1-0" / "0-1".

        Raises ValueError if the result isn't one of those three, the game
        doesn't exist, the game is a bye, or its tournament isn't in progress.
        """
        if result not in PLAYABLE_RESULTS:
            raise ValueError(
                f"invalid result {result!r}: it must be one of {', '.join(PLAYABLE_RESULTS)}"
            )
        game = self.game_repository.get_by_id_or_raise(game_id)
        if game.black_id is None:
            raise ValueError("cannot record a result for a bye")
        tournament = self.get_tournament(game.tournament_id)
        self._require_status(tournament, TournamentStatus.IN_PROGRESS, "record result")

        game.result = result
        self.game_repository.update(game)
        return game

    def advance_round(self, tournament_id: str) -> Tournament:
        """Move an in-progress tournament on to its next round.

        Decided in issue #18:
        - The organizer calls this when every result of the current round has
          been entered. It is never called automatically.
        - It only adds 1 to current_round. It does not create the next
          round's games: the organizer calls pair_current_round for that.
        - It does not finish the tournament. After the last round, the
          organizer calls finish_tournament instead.

        Raises ValueError if the tournament isn't in progress, the current
        round is already the last one, or the current round hasn't been
        paired or still has games without a result.
        """
        tournament = self._get_tournament_in_status(
            tournament_id, TournamentStatus.IN_PROGRESS, "advance round"
        )
        if tournament.current_round >= tournament.total_rounds:
            raise ValueError(
                f"cannot advance round: round {tournament.current_round} is the last round, "
                "use finish_tournament instead"
            )
        self._require_current_round_complete(tournament, "advance round")

        tournament.current_round += 1
        self.repository.update(tournament)
        return tournament

    def finish_tournament(self, tournament_id: str) -> Tournament:
        """Mark an in-progress tournament as finished: after its last round, or early if stuck.

        Finishing is its own action, called by the organizer (decided in issue #18).
        current_round stays at the last round.

        Finishing early (Swiss only, decided in #35): if the next round can't
        be paired without a rematch, the organizer may finish before the last
        round. That works in either of these situations:
        - the current round is complete and the next one can't be paired, or
        - advance_round already moved on, and the current round can't be
          paired (it has no games). current_round then goes back to the last
          round that was played (not decided on #35; Abdul to confirm).
        Only a NoValidPairingError from swiss_pairings counts as "can't be
        paired"; other errors, such as an unknown player, are raised.

        Raises ValueError if the tournament isn't in progress, the current
        round isn't the last one (and it can't finish early), or the current
        round hasn't been paired or has games without a result.

        Once finished, results can no longer be entered or corrected, because
        record_result needs the tournament to be in progress.
        """
        tournament = self._get_tournament_in_status(
            tournament_id, TournamentStatus.IN_PROGRESS, "finish"
        )
        if not self._prepare_early_finish_if_stuck(tournament):
            if tournament.current_round < tournament.total_rounds:
                raise ValueError(
                    f"cannot finish: round {tournament.current_round} of "
                    f"{tournament.total_rounds} is not the last round"
                )
            self._require_current_round_complete(tournament, "finish")

        tournament.status = TournamentStatus.FINISHED
        self.repository.update(tournament)
        return tournament

    def _prepare_early_finish_if_stuck(self, tournament: Tournament) -> bool:
        """If this Swiss is stuck, get it ready to finish early and return True (#35).

        "Stuck" means the next round can't be paired without a rematch
        (NoValidPairingError). The next round is the current one if it has
        no games yet (advance_round already moved on), otherwise the one
        after it. In the first case this sets current_round back to the last
        round that was played, in memory only; finish_tournament saves it.

        Returns False (and changes nothing) for round robin, after a played
        last round (the normal finish applies), or if the next round can be
        paired. Raises ValueError if it is stuck but the current round still
        has games without a result, or if pairing fails for another reason,
        such as a player who isn't a known user.
        """
        if tournament.format != "swiss":
            return False

        round_number = tournament.current_round
        current_round_paired = bool(
            self.game_repository.list_by_tournament(tournament.id, round=round_number)
        )
        if current_round_paired and round_number >= tournament.total_rounds:
            return False  # the last round was played: the normal finish applies

        # Results don't change whether a round can be paired (a game counts
        # as a meeting with or without a result), so we can check this first.
        try:
            self._swiss_pairs(tournament)
        except NoValidPairingError:
            pass
        else:
            return False  # the next round can be paired, so it should be played

        if current_round_paired:
            self._require_current_round_complete(tournament, "finish")
        else:
            tournament.current_round = round_number - 1
        return True

    def cancel_tournament(self, tournament_id: str) -> Tournament:
        """Cancel a tournament that hasn't finished yet.

        Decided in issue #19:
        - It can be cancelled from draft, registration_open or in_progress.
        - Its games are kept as a record of what happened, not deleted.
        - Cancelling is final. Every other action checks the status first,
          so a cancelled tournament can't be reopened, joined, withdrawn
          from, started, paired, advanced or finished, and no results can
          be entered. To run it again, create a new one.

        Raises ValueError if the tournament is already finished or cancelled.
        """
        tournament = self.get_tournament(tournament_id)
        if tournament.status in (TournamentStatus.FINISHED, TournamentStatus.CANCELLED):
            raise ValueError(f"cannot cancel: tournament is already {tournament.status.value!r}")

        tournament.status = TournamentStatus.CANCELLED
        self.repository.update(tournament)
        return tournament

    def delete_tournament(self, tournament_id: str) -> None:
        """Permanently delete a draft tournament (e.g. one made by mistake).

        Decided in issue #19: only drafts can be deleted. Once registration
        has opened, the tournament has to be cancelled instead, so there is
        still a record of it. A draft has no players or games yet (players
        can only register once registration is open), so nothing else needs
        cleaning up.

        Raises ValueError if the tournament doesn't exist or isn't a draft.
        """
        tournament = self.get_tournament(tournament_id)
        if tournament.status != TournamentStatus.DRAFT:
            raise ValueError(
                f"cannot delete: tournament is {tournament.status.value!r}, "
                "only drafts can be deleted (use cancel_tournament instead)"
            )
        self.repository.delete(tournament.id)
