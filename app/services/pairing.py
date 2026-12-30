"""Pairing: deciding who plays whom in each round.

Two formats:
- round_robin_pairings: everyone plays everyone, worked out in advance.
- swiss_pairings: each round is paired from the results so far, so players
  on the same score meet each other.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from app.models import Game
from app.services.standings import total_points


class NoValidPairingError(ValueError):
    """Raised by swiss_pairings when no pairing follows the rules.

    Every option would mean a rematch or a second bye. It is a kind of
    ValueError, so code that catches ValueError still catches it, but
    finish_tournament can tell it apart from other errors (decided in #35:
    the organizer may finish early when the next round can't be paired).
    """


def round_robin_pairings(
    player_ids: list[str],
    round_number: int,
    withdrawn_ids: Iterable[str] = (),
) -> list[tuple[str, str | None]]:
    """Return the (white_id, black_id) pairs for one round of a round robin.

    - round_number starts at 1.
    - Withdrawn players are removed before pairing. Ids in withdrawn_ids that
      are not in player_ids are ignored.
    - With an odd number of players, one player gets a bye each round. A bye
      is returned as (player_id, None), matching how the Game model stores it.
    - Over all the rounds, every pair of players meets exactly once, every
      player gets exactly one bye (odd count only), and whites and blacks are
      shared out as evenly as possible.
    - Fewer than 2 players means there is nothing to pair: returns [].

    Important: the guarantees above only hold if player_ids and withdrawn_ids
    stay the same for every round. The schedule is worked out from the active
    players each time this is called, so if someone withdrew after round 1
    the later rounds would be planned for a different group and pairs could
    repeat. That is why players may only withdraw before round 1 starts
    (decided in issue #7); TournamentService.withdraw_player enforces
    that rule.

    Raises ValueError if a player id is repeated or round_number is out of range.

    How it works (the "circle method"): imagine the players sitting around a
    table. One seat never moves; everyone else shifts seats each round. Seat i
    plays the seat opposite it, so after enough shifts everyone has faced
    everyone. With an odd count, an empty seat (None) is added: whoever sits
    opposite it gets the bye.
    """
    withdrawn = set(withdrawn_ids)
    players = [player_id for player_id in player_ids if player_id not in withdrawn]

    if len(players) != len(set(players)):
        raise ValueError("player ids must be unique")
    if len(players) < 2:
        return []

    # ---------- Seats ----------
    # With an odd count, the empty seat goes in the seat that never moves.
    # That way every player meets the empty seat (gets the bye) exactly once.
    seats: list[str | None] = [None, *players] if len(players) % 2 == 1 else list(players)
    num_seats = len(seats)
    num_rounds = num_seats - 1  # same as Tournament.total_rounds for these players

    if not 1 <= round_number <= num_rounds:
        raise ValueError(f"round_number must be between 1 and {num_rounds}")

    # ---------- Rotate ----------
    # Seat 0 stays put; the other seats move round the table. Shifting by
    # half the table each round (instead of by one) makes colours alternate,
    # so nobody gets a long run of whites or blacks.
    fixed, moving = seats[0], seats[1:]
    shift = ((round_number - 1) * (num_seats // 2)) % len(moving)
    moving = moving[-shift:] + moving[:-shift] if shift else moving
    table = [fixed, *moving]

    # ---------- Pair up ----------
    pairs: list[tuple[str, str | None]] = []
    for board in range(num_seats // 2):
        white, black = table[board], table[num_seats - 1 - board]
        # The player in the fixed seat swaps colour every round. On every
        # other board the player in the first half of the table is white.
        if board == 0 and round_number % 2 == 0:
            white, black = black, white
        if white is None:
            # Bye: the real player goes in the white slot, black is None.
            white, black = black, white
        pairs.append((white, black))
    return pairs


# ---------- Swiss ----------


def swiss_pairings(
    player_ids: list[str],
    ratings: dict[str, int],
    games: list[Game],
) -> list[tuple[str, str | None]]:
    """Return the (white_id, black_id) pairs for the next round of a Swiss.

    - player_ids: the active players, in registration order.
    - ratings: each player's rating (used for ranking).
    - games: every game already paired in this tournament (earlier rounds).
      A game without a result yet gives no points, but still counts as a
      meeting (no rematch) and for colours. In practice every earlier game
      has a result, because advance_round requires it.

    A bye is returned as (player_id, None), like round_robin_pairings.
    Fewer than 2 players means there is nothing to pair: returns [].

    The rules (decided in issue #29):
    1. Ranking: players are ranked by points (win 1, draw 1/2, loss 0,
       bye 1), then rating (highest first), then registration order.
       In round 1 everyone has 0 points, so this is just rating order.
    2. Score groups: players with the same points are paired with each
       other, top half against bottom half (with 8 players in round 1:
       1 v 5, 2 v 6, 3 v 7, 4 v 8). When a group has an odd number of
       players, its lowest-ranked player drops down and plays the
       highest-ranked player of the next group.
    3. No rematches: two players never meet twice.
    4. Bye (odd number of players): the lowest-ranked player who hasn't had
       a bye yet.
    5. Colours: white goes to the player who has had fewer whites. If equal,
       to the player who had black in their last game. If that is equal too,
       the higher-ranked player gets white on boards 1, 3, 5, ... and black
       on boards 2, 4, 6, ..., so whites are shared out evenly.

    If rules 3 and 4 can't both be met (for example, more rounds than the
    players can play without meeting twice), it tries the next-best choices.
    If no pairing works at all, it raises NoValidPairingError.

    Raises ValueError if a player id is repeated or a player has no rating,
    and NoValidPairingError (a kind of ValueError) if no valid pairing exists.
    """
    if len(player_ids) != len(set(player_ids)):
        raise ValueError("player ids must be unique")
    missing = [player_id for player_id in player_ids if player_id not in ratings]
    if missing:
        raise ValueError(f"no rating for player(s): {', '.join(missing)}")
    if len(player_ids) < 2:
        return []

    # ---------- What happened so far ----------
    # Points use the same scoring as the standings (see standings.py).
    points = total_points(games)
    history = _read_history(games)

    # ---------- Rule 1: ranking ----------
    registration_order = {player_id: index for index, player_id in enumerate(player_ids)}
    ranked = sorted(
        player_ids,
        key=lambda p: (-points[p], -ratings[p], registration_order[p]),
    )

    # ---------- Rules 2, 3 and 4: bye and pairs ----------
    bye_player, pairs = _pick_bye_and_pair(ranked, points, history)

    # ---------- Rule 5: colours ----------
    result: list[tuple[str, str | None]] = [*_assign_colours(pairs, ranked, history)]
    if bye_player is not None:
        result.append((bye_player, None))
    return result


@dataclass
class _History:
    """What the earlier games tell us about each player (see _read_history)."""

    opponents: defaultdict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    had_bye: set[str] = field(default_factory=set)
    whites: defaultdict[str, int] = field(default_factory=lambda: defaultdict(int))
    # "white" or "black" in the player's latest game (byes don't count).
    last_colour: dict[str, str] = field(default_factory=dict)


def _read_history(games: list[Game]) -> _History:
    """Collect who has met whom, who had a bye, and each player's colours.

    Earlier games count as meetings and for colours even before they have
    a result, so this looks at every game, played or not.
    """
    history = _History()
    for game in sorted(games, key=lambda g: g.round):
        if game.black_id is None:
            history.had_bye.add(game.white_id)
            continue
        history.opponents[game.white_id].add(game.black_id)
        history.opponents[game.black_id].add(game.white_id)
        history.whites[game.white_id] += 1
        history.last_colour[game.white_id] = "white"
        history.last_colour[game.black_id] = "black"
    return history


def _pick_bye_and_pair(
    ranked: list[str],
    points: dict[str, float],
    history: _History,
) -> tuple[str | None, list[tuple[str, str]]]:
    """Choose the bye (rule 4) and pair everyone else (rules 2 and 3).

    Returns (bye_player, pairs). bye_player is None when the number of
    players is even. Each pair is (higher_ranked, lower_ranked).

    Tries the lowest-ranked player without a bye first. If the others then
    can't be paired without rematches, it tries the next one up. Raises
    ValueError if no choice works.
    """
    if len(ranked) % 2 == 0:
        bye_choices: list[str | None] = [None]
    else:
        bye_choices = [p for p in reversed(ranked) if p not in history.had_bye]

    for bye_player in bye_choices:
        to_pair = [p for p in ranked if p != bye_player]
        pairs = _pair_score_groups(to_pair, points, history.opponents, dead_ends=set())
        if pairs is not None:
            return bye_player, pairs
    raise NoValidPairingError(
        "no valid Swiss pairing: every option would mean a rematch or a second bye"
    )


def _assign_colours(
    pairs: list[tuple[str, str]],
    ranked: list[str],
    history: _History,
) -> list[tuple[str, str]]:
    """Put the pairs in board order and decide who is white (rule 5).

    Board 1 is the pair with the highest-ranked player. Returns
    (white_id, black_id) pairs.
    """
    rank = {player_id: index for index, player_id in enumerate(ranked)}
    whites, last_colour = history.whites, history.last_colour
    in_board_order = sorted(pairs, key=lambda pair: rank[pair[0]])
    result: list[tuple[str, str]] = []
    for board, (higher, lower) in enumerate(in_board_order, start=1):
        if whites[higher] != whites[lower]:
            higher_is_white = whites[higher] < whites[lower]
        elif last_colour.get(higher) != last_colour.get(lower):
            # Exactly one of them had black last time (or only one has played).
            higher_is_white = last_colour.get(higher) == "black" or last_colour.get(lower) == "white"
        else:
            higher_is_white = board % 2 == 1
        result.append((higher, lower) if higher_is_white else (lower, higher))
    return result


def _pair_score_groups(
    ranked: list[str],
    points: dict[str, float],
    opponents: dict[str, set[str]],
    dead_ends: set[tuple[str, ...]],
) -> list[tuple[str, str]] | None:
    """Pair an even-sized, ranked list of players without rematches (rules 2 and 3).

    Returns (higher_ranked, lower_ranked) pairs, or None if it can't be done.

    How it works ("backtracking"): take the top unpaired player and try
    opponents from the most to the least preferred. For each try, pair the
    rest the same way. If the rest gets stuck, undo the try and use the next
    opponent.

    dead_ends remembers groups of players that were already found to be
    impossible to pair, so the same dead end is never explored twice
    (without it, a hopeless round with many players could take minutes).
    """
    if not ranked:
        return []
    if tuple(ranked) in dead_ends:
        return None
    if _has_odd_island(ranked, opponents):
        dead_ends.add(tuple(ranked))
        return None

    player, rest = ranked[0], ranked[1:]
    for opponent in _preferred_opponents(player, rest, points):
        if opponent in opponents[player]:
            continue  # rule 3: no rematches
        remaining = [p for p in rest if p != opponent]
        later_pairs = _pair_score_groups(remaining, points, opponents, dead_ends)
        if later_pairs is not None:
            return [(player, opponent), *later_pairs]
    dead_ends.add(tuple(ranked))
    return None


def _has_odd_island(players: list[str], opponents: dict[str, set[str]]) -> bool:
    """Return True if these players can't possibly all be paired.

    Think of each player as an island, with a bridge between two players who
    haven't met yet (so they are allowed to play). Players you can reach by
    crossing bridges form one bigger island. Nobody can be paired with
    someone on a different island, so an island with an odd number of
    players always leaves someone without an opponent.

    This quick check spots most hopeless cases early, so the backtracking
    doesn't waste time on them.
    """
    unvisited = set(players)
    while unvisited:
        start = unvisited.pop()
        island_size = 1
        to_visit = [start]
        while to_visit:
            current = to_visit.pop()
            reachable = {p for p in unvisited if p not in opponents[current]}
            unvisited -= reachable
            to_visit.extend(reachable)
            island_size += len(reachable)
        if island_size % 2 == 1:
            return True
    return False


def _preferred_opponents(player: str, rest: list[str], points: dict[str, float]) -> list[str]:
    """Order the possible opponents of `player` (the top unpaired player) best first.

    The group is `player` plus everyone in `rest` on the same points. Within
    the group, the ideal opponent is the first player of the bottom half
    (top half v bottom half). An odd-sized group leaves its lowest player
    out, to drop down to the next group.

    Order: the ideal opponent, then the rest of the bottom half, then the
    rest of the top half (lowest-ranked first), then everyone else in ranking order.

    If the player is alone on their score, they have dropped down from the
    group above, so they play the highest-ranked player below them, which
    is simply the next player in ranking order.
    """
    same_score = [p for p in rest if points[p] == points[player]]
    if not same_score:
        return list(rest)  # dropped down: rest is already in ranking order
    group = [player, *same_score]
    paired_size = len(group) - len(group) % 2  # odd group: lowest one drops down
    half = paired_size // 2
    bottom_half = group[half:paired_size]
    top_half = group[1:half]
    preferred = bottom_half + list(reversed(top_half))
    if len(group) % 2 == 1:
        preferred.extend(group[paired_size:])
    return preferred + [p for p in rest if p not in preferred]
