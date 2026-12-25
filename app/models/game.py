from typing import Literal, Self, get_args

from pydantic import BaseModel, Field, model_validator

# The results of a game that was actually played: white won, black won, or a
# draw. This is the one place they are written down (issue #54):
# - Game.result below allows these plus "bye".
# - TournamentService.record_result only lets an organizer enter these
#   ("bye" is set automatically when a round is paired).
# - standings.RESULT_POINTS gives the points for each of them (a test checks
#   it covers exactly these).
PlayableResult = Literal["1-0", "0-1", "1/2-1/2"]

# The same values as a tuple, for checking at runtime: ("1-0", "0-1", "1/2-1/2").
# get_args reads them out of the Literal, so the two can never disagree.
PLAYABLE_RESULTS: tuple[str, ...] = get_args(PlayableResult)


class Game(BaseModel):
    id: str
    tournament_id: str
    round: int = Field(ge=1)
    white_id: str
    black_id: str | None = None  # None means a bye
    # Literal[PlayableResult, "bye"] is the same as Literal["1-0", "0-1", "1/2-1/2", "bye"].
    result: Literal[PlayableResult, "bye"] | None = None  # None means not played yet

    @model_validator(mode="after")
    def check_players(self) -> Self:
        if self.white_id == self.black_id:
            raise ValueError("a player cannot play themselves")
        if (self.black_id is None) != (self.result == "bye"):
            raise ValueError('a bye must have no black player and result "bye"')
        return self
