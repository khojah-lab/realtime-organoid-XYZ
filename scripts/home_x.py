"""Standalone X homing entry point."""
import time

if __package__:
    from .home_axis import home_axis, run
else:
    from home_axis import home_axis, run


def home_x(pressed, step, seek_limit, release_limit, sleep=time.sleep):
    return home_axis(pressed, step, seek_limit, release_limit, sleep, pin=17)


if __name__ == "__main__":
    run("x")
