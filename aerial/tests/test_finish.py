import logging

from aerial import finish

LOG = logging.getLogger('test')


def go(codes, busy=()):
    ran, waits, busy = [], [], list(busy)

    def step(module):
        ran.append(module.split('.')[1])
        return codes[module.split('.')[1]].pop(0)
    return finish.finish(step, lambda: bool(busy) and busy.pop(0), LOG, waits.append), ran, waits


def test_waits_for_the_running_cut_then_does_everything():
    assert go({'cut': [0], 'pack': [0], 'report': [0]}, [True, True, False]) == (None, ['cut', 'pack', 'report'], [30, 30])


def test_cut_is_tried_again():
    assert go({'cut': [1, 1, 0], 'pack': [0], 'report': [0]}) == (None, ['cut', 'cut', 'cut', 'pack', 'report'], [600, 600])


def test_stops_where_it_fails():
    assert go({'cut': [1] * 6})[:2] == ('aerial.cut', ['cut'] * 6)
    assert go({'cut': [0], 'pack': [1]})[:2] == ('aerial.pack', ['cut', 'pack'])


def test_running_note(tmp_path):
    assert not finish.running(tmp_path, 'aerial.cut')
    (tmp_path / 'running.txt').write_text('999999')
    assert not finish.running(tmp_path, 'aerial.cut')
