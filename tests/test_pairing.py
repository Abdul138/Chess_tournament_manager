import random
from collections import Counter
from itertools import combinations

import pytest

from app.models import Game, Tournament
from app.services.pairing import round_robin_pairings, swiss_pairings


def ids(count):
    return [f"u{number}" for number in range(1, count + 1)]


def all_rounds(players, withdrawn_ids=()):
    """Pair every round of a round robin and return them as a list of rounds."""
    active = [p for p in players if p not in withdrawn_ids]
    num_rounds = len(active) - 1 if len(active) % 2 == 0 else len(active)
    return [round_robin_pairings(players, r, withdrawn_ids) for r in range(1, num_rounds + 1)]


# ---------- Small examples ----------

def test_two_players_play_once():
    assert round_robin_pairings(["a", "b"], 1) == [("a", "b")]


def test_three_players_one_bye_per_round():
    rounds = all_rounds(["a", "b", "c"])

    assert len(rounds) == 3
    for pairs in rounds:
        byes = [white for white, black in pairs if black is None]
        assert len(byes) == 1


def test_fewer_than_two_players_returns_empty_list():
    assert round_robin_pairings([], 1) == []
    assert round_robin_pairings(["a"], 1) == []


def test_does_not_change_the_input_list():
    players = ids(5)

    round_robin_pairings(players, 2, withdrawn_ids=["u3"])

    assert players == ids(5)


# ---------- Whole-tournament rules ----------

@pytest.mark.parametrize("count", range(2, 13))
def test_every_pair_meets_exactly_once(count):
    players = ids(count)
    games = Counter()
    for pairs in all_rounds(players):
        for white, black in pairs:
            if black is not None:
                games[frozenset((white, black))] += 1

    assert set(games) == {frozenset(pair) for pair in combinations(players, 2)}
    assert set(games.values()) == {1}


@pytest.mark.parametrize("count", range(2, 13))
def test_each_player_appears_once_per_round(count):
    players = ids(count)
    for pairs in all_rounds(players):
        seated = [p for pair in pairs for p in pair if p is not None]
        assert sorted(seated) == sorted(players)


@pytest.mark.parametrize("count", [3, 5, 7, 9, 11])
def test_odd_count_everyone_gets_exactly_one_bye(count):
    players = ids(count)
    byes = Counter(white for pairs in all_rounds(players) for white, black in pairs if black is None)

    assert byes == Counter({player: 1 for player in players})


@pytest.mark.parametrize("count", range(2, 13))
def test_colours_are_balanced(count):
    """Whites and blacks differ by at most one for every player."""
    whites, blacks = Counter(), Counter()
    for pairs in all_rounds(ids(count)):
        for white, black in pairs:
            if black is not None:
                whites[white] += 1
                blacks[black] += 1

    for player in ids(count):
        assert abs(whites[player] - blacks[player]) <= 1


@pytest.mark.parametrize("count", range(3, 13))
def test_no_long_runs_of_the_same_colour(count):
    """Nobody gets the same colour more than twice in a row (byes are skipped)."""
    history = {player: "" for player in ids(count)}
    for pairs in all_rounds(ids(count)):
        for white, black in pairs:
            if black is not None:
                history[white] += "W"
                history[black] += "B"

    for colours in history.values():
        assert "WWW" not in colours and "BBB" not in colours


@pytest.mark.parametrize("count", range(2, 13))
def test_round_count_matches_tournament_total_rounds(count):
    """With no withdrawals, the last allowed round is Tournament.total_rounds."""
    tournament = Tournament(
        id="t1", name="Club RR", organizer_id="u0", format="round_robin",
        max_players=20, player_ids=ids(count),
    )

    assert round_robin_pairings(tournament.player_ids, tournament.total_rounds) != []
    with pytest.raises(ValueError):
        round_robin_pairings(tournament.player_ids, tournament.total_rounds + 1)


# ---------- Withdrawn players ----------

def test_withdrawn_players_are_not_paired():
    pairs = round_robin_pairings(ids(4), 1, withdrawn_ids=["u2"])

    seated = {p for pair in pairs for p in pair}
    assert "u2" not in seated
    # 3 players left: one game and one bye.
    assert len(pairs) == 2
    assert None in seated


def test_withdrawn_players_are_left_out_of_the_whole_schedule():
    rounds = all_rounds(ids(5), withdrawn_ids=["u5"])

    # 4 active players -> 3 rounds of 2 games, no byes.
    assert len(rounds) == 3
    for pairs in rounds:
        assert len(pairs) == 2
        assert all(black is not None for _, black in pairs)
        assert "u5" not in {p for pair in pairs for p in pair}


@pytest.mark.parametrize("count", range(3, 10))
def test_round_count_matches_total_rounds_with_a_withdrawal(count):
    """Tournament.total_rounds and the pairing agree once someone has withdrawn."""
    tournament = Tournament(
        id="t1", name="Club RR", organizer_id="u0", format="round_robin",
        max_players=20, player_ids=ids(count), withdrawn_ids=[ids(count)[0]],
    )
    players, withdrawn = tournament.player_ids, tournament.withdrawn_ids

    assert round_robin_pairings(players, tournament.total_rounds, withdrawn) != []
    with pytest.raises(ValueError):
        round_robin_pairings(players, tournament.total_rounds + 1, withdrawn)


# ---------- Bad input ----------

@pytest.mark.parametrize("round_number", [0, -1, 4])
def test_round_out_of_range_raises(round_number):
    # 4 players -> rounds 1 to 3.
    with pytest.raises(ValueError):
        round_robin_pairings(ids(4), round_number)


def test_odd_count_last_round_is_allowed():
    # 5 players -> 5 rounds (one extra because of the byes).
    assert len(round_robin_pairings(ids(5), 5)) == 3


def test_duplicate_player_ids_raise():
    with pytest.raises(ValueError):
        round_robin_pairings(["a", "b", "a"], 1)


# ========== Swiss (issue #29) ==========

def flat_ratings(players, start=2000):
    """Ratings that go down in list order: the first player is rated highest."""
    return {player: start - 10 * index for index, player in enumerate(players)}


def game(round, white, black, result):
    return Game(id=f"{round}-{white}-{black}", tournament_id="t1", round=round,
                white_id=white, black_id=black, result=result)


def as_sets(pairs):
    return {frozenset(pair) for pair in pairs if pair[1] is not None}


# ---------- Round 1 ----------

def test_swiss_round_one_top_half_v_bottom_half_with_alternating_colours():
    players = ids(8)

    pairs = swiss_pairings(players, flat_ratings(players), [])

    # 1 v 5, 2 v 6, 3 v 7, 4 v 8; the higher-ranked player is white on boards 1 and 3.
    assert pairs == [("u1", "u5"), ("u6", "u2"), ("u3", "u7"), ("u8", "u4")]


def test_swiss_round_one_sorts_by_rating_then_registration_order():
    ratings = {"a": 1200, "b": 1500, "c": 1200, "d": 1800}  # ranked d, b, a, c

    pairs = swiss_pairings(["a", "b", "c", "d"], ratings, [])

    assert pairs == [("d", "a"), ("c", "b")]


def test_swiss_round_one_bye_goes_to_lowest_rated():
    players = ids(5)

    pairs = swiss_pairings(players, flat_ratings(players), [])

    assert pairs[-1] == ("u5", None)
    assert as_sets(pairs) == {frozenset(("u1", "u3")), frozenset(("u2", "u4"))}


def test_swiss_fewer_than_two_players_returns_empty_list():
    assert swiss_pairings([], {}, []) == []
    assert swiss_pairings(["u1"], {"u1": 1000}, []) == []


# ---------- Later rounds ----------

def test_swiss_pairs_players_on_the_same_score():
    players = ids(4)
    games = [game(1, "u1", "u3", "0-1"), game(1, "u4", "u2", "1-0")]  # u3 and u4 won

    pairs = swiss_pairings(players, flat_ratings(players), games)

    assert as_sets(pairs) == {frozenset(("u3", "u4")), frozenset(("u1", "u2"))}


def test_swiss_odd_score_group_drops_its_lowest_player():
    players = ids(6)
    # After round 1: u1, u2, u3 on 1 point; u4, u5, u6 on 0.
    games = [game(1, "u1", "u4", "1-0"), game(1, "u5", "u2", "0-1"), game(1, "u3", "u6", "1-0")]

    pairs = swiss_pairings(players, flat_ratings(players), games)

    # Top group u1, u2, u3: u1 v u2, and u3 drops down to play the top of the next group (u4).
    # The rest: u5 v u6.
    assert as_sets(pairs) == {
        frozenset(("u1", "u2")), frozenset(("u3", "u4")), frozenset(("u5", "u6")),
    }


def test_swiss_never_pairs_a_rematch():
    players = ids(4)
    # Every result a draw, so everyone is on the same score; the ideal pairs already met.
    games = [game(1, "u1", "u3", "1/2-1/2"), game(1, "u4", "u2", "1/2-1/2")]

    pairs = swiss_pairings(players, flat_ratings(players), games)

    assert not as_sets(pairs) & {frozenset(("u1", "u3")), frozenset(("u2", "u4"))}


def test_swiss_bye_skips_players_who_already_had_one():
    players = ids(3)
    games = [game(1, "u1", "u2", "1-0"), game(1, "u3", None, "bye")]

    pairs = swiss_pairings(players, flat_ratings(players), games)

    # u3 already had the bye; u2 is the lowest-ranked player without one.
    assert pairs[-1] == ("u2", None)
    assert as_sets(pairs) == {frozenset(("u1", "u3"))}


def test_swiss_ranking_counts_a_bye_as_one_point_and_a_draw_as_half():
    players = ids(5)
    # After round 1: u2 (bye) and u3 (win) on 1, u4 and u5 (draw) on 1/2, u1 on 0.
    games = [game(1, "u1", "u3", "0-1"), game(1, "u4", "u5", "1/2-1/2"), game(1, "u2", None, "bye")]

    pairs = swiss_pairings(players, flat_ratings(players), games)

    # u1 is last, so u1 gets the bye. u2 v u3 would leave u4 v u5, a rematch,
    # so u2 plays the next best opponent (u4) and u3 plays u5.
    # (If the bye gave no point, u2 would be ranked down with u1 and the
    # pairs would be u3 v u4 and u2 v u5.)
    assert pairs[-1] == ("u1", None)
    assert as_sets(pairs) == {frozenset(("u2", "u4")), frozenset(("u3", "u5"))}


def test_swiss_games_without_a_result_give_no_points():
    players = ids(4)
    games = [game(1, "u1", "u3", None), game(1, "u4", "u2", None)]

    pairs = swiss_pairings(players, flat_ratings(players), games)

    # Everyone is still on 0 points, so it's one group. The ideal pairs (u1 v u3,
    # u2 v u4) would be rematches, so u1 takes the next of the bottom half (u4).
    assert as_sets(pairs) == {frozenset(("u1", "u4")), frozenset(("u2", "u3"))}


# ---------- Colours ----------

def test_swiss_white_goes_to_the_player_with_fewer_whites():
    players = ids(6)
    games = [
        # u1 wins every game with black, black, white (1 white, white last).
        # u2 wins every game with white, white, black (2 whites, black last).
        game(1, "u3", "u1", "0-1"), game(1, "u2", "u6", "1-0"), game(1, "u4", "u5", "1/2-1/2"),
        game(2, "u4", "u1", "0-1"), game(2, "u2", "u5", "1-0"), game(2, "u3", "u6", "1/2-1/2"),
        game(3, "u1", "u5", "1-0"), game(3, "u4", "u2", "0-1"), game(3, "u6", "u3", "1/2-1/2"),
    ]

    pairs = swiss_pairings(players, flat_ratings(players), games)

    # u1 and u2 are alone on 3 points, so they meet on board 1. u1 has had
    # fewer whites, so u1 is white, even though u2 had black last.
    assert pairs[0] == ("u1", "u2")


def test_swiss_equal_whites_player_who_had_black_last_gets_white():
    players = ids(4)
    games = [
        # u1: black then white. u2: white then black. Both win both games.
        game(1, "u3", "u1", "0-1"), game(1, "u2", "u4", "1-0"),
        game(2, "u1", "u4", "1-0"), game(2, "u3", "u2", "0-1"),
    ]

    pairs = swiss_pairings(players, flat_ratings(players), games)

    # Board 1, u1 v u2: one white each, but u2 had black last, so u2 is white
    # (board alternation alone would have made the higher-ranked u1 white).
    # Board 2, u3 v u4: u4 has had fewer whites (0 v 2), so u4 is white.
    assert pairs == [("u2", "u1"), ("u4", "u3")]


def test_swiss_player_with_only_a_bye_so_far_gives_white_to_opponent_who_had_black():
    players = ids(3)
    # Round 1: u1 had the bye (so no colour yet); u3 beat u2 with black.
    games = [game(1, "u2", "u3", "0-1"), game(1, "u1", None, "bye")]

    pairs = swiss_pairings(players, flat_ratings(players), games)

    # u1 and u3 are on 1 point and meet; u2 gets the bye. Neither has had
    # white, but u3 had black last, so u3 is white (board alternation alone
    # would have made the higher-ranked u1 white on board 1).
    assert pairs == [("u3", "u1"), ("u2", None)]


# ---------- Bad input and impossible rounds ----------

def test_swiss_raises_when_no_pairing_avoids_a_rematch():
    players = ids(2)
    games = [game(1, "u1", "u2", "1-0")]

    with pytest.raises(ValueError, match="no valid Swiss pairing"):
        swiss_pairings(players, flat_ratings(players), games)


def test_swiss_raises_when_everyone_already_had_a_bye():
    players = ids(3)
    games = [
        game(1, "u1", "u2", "1-0"), game(1, "u3", None, "bye"),
        game(2, "u1", "u3", "1-0"), game(2, "u2", None, "bye"),
        game(3, "u2", "u3", "1-0"), game(3, "u1", None, "bye"),
    ]

    with pytest.raises(ValueError, match="no valid Swiss pairing"):
        swiss_pairings(players, flat_ratings(players), games)


def test_swiss_hopeless_round_fails_fast():
    # 30 players in two halves; everyone has already played everyone in the
    # other half, so each half (15 players, an odd number) can only play
    # among itself, and someone in each half is always left over.
    first = [f"a{n}" for n in range(15)]
    second = [f"b{n}" for n in range(15)]
    players = first + second
    games = [game(1, a, b, "1/2-1/2") for a in first for b in second]

    with pytest.raises(ValueError, match="no valid Swiss pairing"):
        swiss_pairings(players, flat_ratings(players), games)  # would take minutes without the island check


def test_swiss_duplicate_player_ids_raise():
    with pytest.raises(ValueError, match="unique"):
        swiss_pairings(["u1", "u1"], {"u1": 1000}, [])


def test_swiss_missing_rating_raises():
    with pytest.raises(ValueError, match="no rating for player"):
        swiss_pairings(["u1", "u2"], {"u1": 1000}, [])


# ---------- Whole tournaments with random results ----------

def play_swiss(players, num_rounds, seed):
    """Play a whole Swiss with random results and return every game."""
    rng = random.Random(seed)
    ratings = {player: rng.randint(800, 2400) for player in players}
    games = []
    for round_number in range(1, num_rounds + 1):
        for white, black in swiss_pairings(players, ratings, games):
            result = "bye" if black is None else rng.choice(["1-0", "0-1", "1/2-1/2"])
            games.append(game(round_number, white, black, result))
    return games


@pytest.mark.parametrize("count", range(2, 11))
@pytest.mark.parametrize("seed", range(5))
def test_swiss_whole_tournament_rules(count, seed):
    players = ids(count)
    # At most about half as many rounds as players: with more, a Swiss can
    # run out of rematch-free pairings, depending on the results.
    num_rounds = min(count // 2, 5)

    games = play_swiss(players, num_rounds, seed)

    for round_number in range(1, num_rounds + 1):
        in_round = [g for g in games if g.round == round_number]
        seated = [g.white_id for g in in_round] + [g.black_id for g in in_round if g.black_id]
        assert sorted(seated) == sorted(players)  # everyone plays exactly once
    pairs = [frozenset((g.white_id, g.black_id)) for g in games if g.black_id]
    assert len(pairs) == len(set(pairs))  # no rematches
    byes = [g.white_id for g in games if g.black_id is None]
    assert len(byes) == len(set(byes))  # nobody gets two byes
    # Colour balance isn't checked here: the simple colour rule (#29) can
    # still give someone e.g. 4 whites in 5 rounds. Stricter colour rules
    # ("no three in a row") were left for later.
