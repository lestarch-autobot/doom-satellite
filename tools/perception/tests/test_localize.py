import numpy as np

from doom_perception.labels import COLUMN_X
from doom_perception.localize import WALL_WITHIN, Localizer


def filter_seeing(depth):
    where = Localizer(np.zeros(3), np.zeros((256, 3), np.uint8))
    where.view = np.full(len(COLUMN_X), float(depth))
    return where


def test_a_wall_ahead_that_the_picture_does_not_show_counts_against_being_held_by_it():
    # On stairs every step looks like the last, so the pictures fit standing still as well as climbing.
    assert filter_seeing(400)._open_ahead(0.0, (0, 1.0))
    assert filter_seeing(400)._open_ahead(np.pi / 2, (1, 1.0))


def test_a_wall_the_picture_shows_close_ahead_can_hold_the_player():
    assert not filter_seeing(WALL_WITHIN - 8)._open_ahead(0.0, (0, 1.0))


def test_a_wall_beside_or_behind_is_not_judged_by_the_picture():
    where = filter_seeing(400)
    assert not where._open_ahead(0.0, (1, 1.0))
    assert not where._open_ahead(0.0, (0, -1.0))
    assert not where._open_ahead(np.radians(40), (0, 1.0))


def test_something_standing_close_may_be_what_holds_the_player():
    where = filter_seeing(400)
    where.view = None  # a monster or barrel within reach
    assert not where._open_ahead(0.0, (0, 1.0))
