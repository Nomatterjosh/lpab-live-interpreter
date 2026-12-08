"""Apply temporary Zoom volume changes outside the interpreter process."""

import sys

import psutil
import winaudio

ZOOM_VOLUME = 0.22


def main(pid):
    tree = {pid, *(child.pid for child in psutil.Process(pid).children(recursive=True))}
    prior = {}
    try:
        for session in winaudio.list_sessions():
            if session.pid in tree and session.volume > ZOOM_VOLUME:
                previous = session.volume
                session.set_volume(ZOOM_VOLUME)
                prior[session.pid] = previous
        # The parent closes this pipe when the translation finishes.
        sys.stdin.buffer.read(1)
    finally:
        for session in winaudio.list_sessions() if prior else ():
            if session.pid in prior and abs(session.volume - ZOOM_VOLUME) < 0.005:
                session.set_volume(prior[session.pid])


if __name__ == "__main__":
    main(int(sys.argv[1]))
