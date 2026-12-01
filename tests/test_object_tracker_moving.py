"""TrackedObject.is_moving: Euclidean x/y shift between first and last bbox."""
from app.services.object_tracker import ObjectTracker, TrackedObject


def _obj(first, last):
    return TrackedObject(0, "person", 0.0, 1.0, [(*first, 10, 10), (*last, 10, 10)], [0.9, 0.9])


def test_vertical_only_shift_over_threshold_is_moving():
    assert _obj((100, 100), (100, 170)).is_moving() is True


def test_horizontal_only_shift_over_threshold_is_moving():
    assert _obj((100, 100), (170, 100)).is_moving() is True


def test_small_shift_on_both_axes_is_not_moving():
    assert _obj((100, 100), (130, 130)).is_moving() is False  # ~42 px


def test_missing_track_is_kept_for_matching_but_not_reported_as_current_motion():
    tracker = ObjectTracker()
    old_track, = tracker.update([("person", (0, 0, 200, 200), 0.9)], now=0)
    tracker.update([("person", (65, 0, 200, 200), 0.9)], now=1)
    assert tracker.get_moving_objects(now=1) == [old_track]
    tracker.update([("car", (500, 500, 200, 200), 0.9)], now=1.5)
    assert tracker.get_moving_objects(now=1.5) == []
    returned, = tracker.update([("person", (70, 0, 200, 200), 0.9)], now=2)
    assert returned.object_id == old_track.object_id
