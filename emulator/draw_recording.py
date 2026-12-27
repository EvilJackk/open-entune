"""Draws drawing.pkl, a recording of run_unit.py: one picture_NN.png for each finished picture.

Run it in the folder of the recording: python draw_recording.py"""

import pickle

from replay import Replay, on_black


def main():
    with open('drawing.pkl', 'rb') as file:
        calls = pickle.load(file)
    replay = Replay()
    for call in calls:
        if replay.draw(call):
            picture = on_black(replay.picture())
            picture.convert('RGB').save('picture_%02d.png' % replay.pictures)
            colors = len(picture.getcolors(1 << 20) or [])
            print('picture %d, unit time %.3f s, %d colors' % (replay.pictures, call[1], colors))
    print('calls', replay.calls, 'not handled', replay.unknown)


if __name__ == '__main__':
    main()
