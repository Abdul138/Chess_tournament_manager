"""Standings: who is winning, worked out from the recorded game results.

Like pairing.py, this module has no files and no HTTP: it takes the players
and the games, and returns the standings. That makes it easy to test.

Rules (decided in issue #20):

- Points: win = 1, draw = 0.5, loss = 0, bye = 1.
- Games with no result yet (result=None) are ignored.
- Withdrawn players are left out. The caller passes only the active players.
- Players with the same points are ordered by these tie-breaks, in order:
    1. Head-to-head: points scored in the games between the tied players.
    2. Sonneborn-Berger: for every opponent you beat, add their points;
       for every opponent you drew with, add half their points.
       (Beating strong players counts for more than beating weak ones.)
    3. Number of wins.
- Players still tied after all three share the same rank, e.g. 1, 2, 2, 4.

Details the issue didn't spell out, chosen here (see the PR for #20):

- Head-to-head is worked out once for each group of players on the same
  points, using only the games played inside that group.
- A bye gives 1 point, but it is not a game against anyone, so it adds
  nothing to Sonneborn-Berger and does not count as a win. (In a finished
  round robin with an odd number of players, everyone gets exactly one bye,
  so this treats everyone the same. Mid-tournament, a player who has
  already had their bye can be a point ahead of someone still waiting for
  theirs.)
"""

from collections import defaultdict
from dataclasses import dataclass

from app.models import Game, PlayableResult

# Points each side gets for a result: (white's points, black's points).
# It has one entry for each of the PLAYABLE_RESULTS listed next to the Game
# model (issue #54); a test checks that the two always match.
RESULT_POINTS: dict[PlayableResult, tuple[float, float]] = {
    "1-0": (1.0, 0.0),
    "0-1": (0.0, 1.0),
    "1/2-1/2": (0.5, 0.5),
}
BYE_POINTS = 1.0


def total_points(games: list[Game]) -> defaultdict[str, float]:
    """Add up each player's points from the games (win 1, draw 0.5, loss 0, bye 1).

    Games with no result yet give no points. This is the one place the
    scoring rule is written down: the standings and Swiss pairing both use it.

    Returns a defaultdict, so a player who hasn't scored (or hasn't played
    at all) simply has 0.0 points.
    """
    points: defaultdict[str, float] = defaultdict(float)
    for game in games:
        if game.result is None:
            continue  # not played yet
        if game.result == "bye":
            points[game.white_id] += BYE_POINTS
            continue
        white_points, black_points = RESULT_POINTS[game.result]
        points[game.white_id] += white_points
        points[game.black_id] += black_points
    return points


@dataclass(frozen=True)
class Standing:
    """One row of the standings table.

    head_to_head only means something when compared between players on the
    same points: it counts the points scored against those players.
    """

    rank: int
    player_id: str
    points: float
    head_to_head: float
    sonneborn_berger: float
    wins: int


def calculate_standings(player_ids: list[str], games: list[Game]) -> list[Standing]:
    """Return one Standing per player, best first.

    player_ids should be the active (not withdrawn) players. games can be
    every game of the tournament: unplayed games are skipped. Players with
    exactly the same points and tie-breaks keep their order from player_ids
    and share a rank.

    Raises ValueError if a player id is repeated.
    """
    if len(player_ids) != len(set(player_ids)):
        raise ValueError("player ids must be unique")

    points = total_points(games)
    played, wins = _played_games(games)
    head_to_head = _head_to_head(played, points, player_ids)
    sonneborn_berger = _sonneborn_berger(played, points)
    return _rank(player_ids, points, head_to_head, sonneborn_berger, wins)


# ---------- Helpers for calculate_standings ----------

# One played game seen from one player's side:
# (player, opponent, points the player scored).
_PlayedGame = tuple[str, str, float]


def _played_games(games: list[Game]) -> tuple[list[_PlayedGame], defaultdict[str, int]]:
    """Return every played game from each player's side, and each player's wins.

    Each game appears twice in the list, once from each player's side. Byes
    and unplayed games are not games against anyone, so they're skipped.
    """
    played: list[_PlayedGame] = []
    wins: defaultdict[str, int] = defaultdict(int)
    for game in games:
        if game.result not in RESULT_POINTS:
            continue  # a bye, or not played yet
        white_points, black_points = RESULT_POINTS[game.result]
        played.append((game.white_id, game.black_id, white_points))
        played.append((game.black_id, game.white_id, black_points))
        if white_points == 1.0:
            wins[game.white_id] += 1
        elif black_points == 1.0:
            wins[game.black_id] += 1
    return played, wins


def _head_to_head(
    played: list[_PlayedGame], points: defaultdict[str, float], player_ids: list[str]
) -> defaultdict[str, float]:
    """Tie-break 1: points scored against players on the same points.

    Players on the same points form a group. Only games played inside a
    group count towards head-to-head.
    """
    listed = set(player_ids)
    head_to_head: defaultdict[str, float] = defaultdict(float)
    for player, opponent, scored in played:
        both_listed = player in listed and opponent in listed
        if both_listed and points[player] == points[opponent]:
            head_to_head[player] += scored
    return head_to_head


def _sonneborn_berger(
    played: list[_PlayedGame], points: defaultdict[str, float]
) -> defaultdict[str, float]:
    """Tie-break 2: the points of every opponent you beat, plus half of every one you drew."""
    sonneborn_berger: defaultdict[str, float] = defaultdict(float)
    for player, opponent, scored in played:
        # scored is 1 for a win, 0.5 for a draw, 0 for a loss.
        sonneborn_berger[player] += scored * points[opponent]
    return sonneborn_berger


def _rank(
    player_ids: list[str],
    points: defaultdict[str, float],
    head_to_head: defaultdict[str, float],
    sonneborn_berger: defaultdict[str, float],
    wins: defaultdict[str, int],
) -> list[Standing]:
    """Sort the players best first and give each a rank; fully tied players share one.

    The defaultdicts give 0 for a player who has no entry (e.g. no wins).
    """

    def sort_key(player_id: str) -> tuple[float, float, float, int]:
        return (
            points[player_id],
            head_to_head[player_id],
            sonneborn_berger[player_id],
            wins[player_id],
        )

    # sorted() keeps the original order for equal keys, so fully tied
    # players stay in player_ids order.
    ordered = sorted(player_ids, key=sort_key, reverse=True)

    standings: list[Standing] = []
    for position, player_id in enumerate(ordered, start=1):
        if standings and sort_key(player_id) == sort_key(standings[-1].player_id):
            rank = standings[-1].rank  # fully tied: share the rank above
        else:
            rank = position
        standings.append(
            Standing(
                rank=rank,
                player_id=player_id,
                points=points[player_id],
                head_to_head=head_to_head[player_id],
                sonneborn_berger=sonneborn_berger[player_id],
                wins=wins[player_id],
            )
        )
    return standings
