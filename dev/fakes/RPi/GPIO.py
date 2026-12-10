"""Stand-in for RPi.GPIO: records nothing, models released active-low limit switches."""
BCM = "BCM"
IN = "IN"
OUT = "OUT"
HIGH = 1
LOW = 0


def setmode(mode): pass
def setup(pin, direction): pass
def output(pin, value): pass
def input(pin): return HIGH if pin in (17, 27) else LOW
def cleanup(): pass
