"""Cancellation, eviction and branch order with partially consumed streams."""

from elliottwaver.engine.experimental_retry import Replay


def test_unseen_tail_survives_a_limited_round():
    replay = Replay()
    key = ("parent", "witness", (1, 2, 3))
    moved = []

    def choices():
        for row in (2, 1, 3):
            moved.append(row)
            yield row

    stream = replay.resume(key, choices())
    assert next(stream) == 2
    stream.close()
    assert moved == [2]
    assert list(replay.resume(key, choices())) == [2, 1, 3]
    assert moved == [2, 1, 3]
    assert list(replay.resume(key, choices())) == [2, 1, 3]
    assert moved == [2, 1, 3]
    for other in [("parent2", *key[1:]), ("parent", "new", key[-1])]:
        assert list(replay.resume(other, choices())) == [2, 1, 3]
    assert moved == [2, 1, 3] * 3


def test_exhausted_storage_and_rule_bound():
    replay = Replay(saved=32767)
    key = ("q", ())
    for _ in range(3):
        assert list(replay.resume(key, [1, 2, 3])) == [1, 2, 3]
    assert not replay.streams
    for i in range(16385):
        replay.record(i, ())
    assert replay.lookup(16384) is None
    assert replay.lookup(0) == ()
