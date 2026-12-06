from reel_radar.frames import frame_times


def test_frame_times_are_slice_midpoints():
    assert frame_times(60, 3) == [10.0, 30.0, 50.0]


def test_frame_times_empty_for_bad_input():
    assert frame_times(0, 4) == [] and frame_times(10, 0) == []
