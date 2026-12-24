"""Call budgets for the polled bridge, OBS policies, and clip workers.

    python tests/test_perf_calls.py      # needs pytest: pip install pytest
"""
import os
import sys
from collections import Counter
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from obsauto import audio_routes, mic_policy
from spike import app
from test_v4_snapshot import _stub_api


def test_deferred_rows_and_revisions(tmp_path, monkeypatch):
    api = _stub_api(str(tmp_path), str(tmp_path / 'rec'))
    thumb = Mock(return_value='data:image/webp;base64,TEST')
    api._poster_data_url = thumb
    monkeypatch.setattr(app.thumbs, 'available', lambda: True)
    light = api._snapshot_clips_panel()
    assert light['clips'] == [] and light['rows'] == 'deferred'
    thumb.assert_not_called()
    full = api.clips_rows()
    assert full['clips'][0]['thumb'] == thumb.return_value
    assert {k: v for k, v in light.items() if k not in ('clips', 'rows')} == {
        k: v for k, v in full.items() if k != 'clips'}
    assert light['summary']['count'] == 1
    baseline = light['revision']
    api._thumb_data_cache['poster'] = thumb.return_value
    update = api._snapshot_clips_panel()
    assert update['revision'] == baseline and update['thumbs_revision'] > light['thumbs_revision']
    for field, value in [('_clips_cache', list(api._clips_cache)), ('_clips_root', 'other'),
                         ('_clips_error', 'one'), ('_clips_error', 'two')]:
        setattr(api, field, value)
        revision = api._snapshot_clips_panel()['revision']
        assert revision > baseline
        baseline = revision
    api._clips_cache.clear()
    assert api._snapshot_clips_panel()['revision'] > baseline
    thumb.assert_called_once()


def test_mic_device_ttl_and_live_reads(monkeypatch):
    calls = Counter()
    device = ['a']
    clock = [0]

    def call(method, args):
        calls[method] += 1
        if method == 'GetInputSettings':
            return {'inputSettings': {'device_id': device[0]}}
        if method == 'GetInputPropertiesListPropertyItems':
            return {'propertyItems': [{'itemValue': device[0], 'itemName': 'Mic'}]}
        return {}

    obs = SimpleNamespace(call=call, get_record_status=Mock(return_value={}),
                          get_input_list=lambda: [{'inputName': 'mic', 'inputKind': 'wasapi_input_capture'}])
    monkeypatch.setattr(mic_policy.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(mic_policy, '_hold', {})
    for now, current, probes in [(0, 'a', 1), (29, 'a', 1), (30, 'a', 2), (31, 'b', 3)]:
        clock[0], device[0] = now, current
        mic_policy.enforce(obs, '', '', 'unknown', '', record_status={})
        assert calls['GetInputPropertiesListPropertyItems'] == probes
    assert calls['GetInputSettings'] == calls['GetInputMute'] == 4
    obs.get_record_status.assert_not_called()
    mic_policy.enforce(obs, '', '', 'unknown', '')
    obs.get_record_status.assert_called_once()


def test_audio_uses_supplied_status(monkeypatch):
    obs = SimpleNamespace(get_record_status=Mock(return_value={'outputActive': True}),
                          get_input_list=lambda: [], call=lambda *args: {})
    latch = Mock(return_value=False)
    monkeypatch.setattr(audio_routes, '_note_recording', latch)
    monkeypatch.setattr(audio_routes, '_recorded_mask', lambda obs: 15)
    monkeypatch.setattr(audio_routes, '_known_game_exes', set)
    audio_routes.enforce(obs, playing=[], record_status={})
    obs.get_record_status.assert_not_called()
    latch.assert_called_once_with(False, 15)
    audio_routes.enforce(obs, playing=[])
    obs.get_record_status.assert_called_once()
    latch.assert_called_with(True, 15)


def inline_worker(monkeypatch):
    monkeypatch.setattr(app.threading, 'Thread', lambda target, **kw: SimpleNamespace(start=target))


@pytest.mark.parametrize('exists, budget', [(True, 8), (False, 24)])
def test_poster_budget(monkeypatch, exists, budget):
    api = app.Api.__new__(app.Api)
    api._clip_catalog = SimpleNamespace(_app_dir='stub')
    api._clip_durations = {}
    api._thumbs_added = 0
    inline_worker(monkeypatch)
    monkeypatch.setattr(app.thumbs, 'available', lambda: True)
    monkeypatch.setattr(app.thumbs, 'have_poster', lambda *args: False)
    monkeypatch.setattr(app.thumbs, 'duration_of', lambda path: 10)
    extract = Mock(return_value='poster')
    monkeypatch.setattr(app.thumbs, 'extract_poster', extract)
    probe = Mock(return_value=exists)
    monkeypatch.setattr(app.os.path, 'isfile', probe)
    clips = [dict(location='remote', rel=str(i), nas_path=str(i), mtime=i) for i in range(40)]
    clips[-1]['location'] = 'local'
    clips[-2]['availability'] = 'offline'
    api._queue_poster_work(clips)
    expected = [str(i) for i in range(37, 37 - budget, -1)]
    assert [c.args[0] for c in probe.call_args_list] == expected
    assert [c.args[2] for c in extract.call_args_list] == (expected if exists else [])


def test_scan_budget_and_dirty_events(tmp_path, monkeypatch):
    api = _stub_api(str(tmp_path), str(tmp_path / 'rec'))
    del api._ensure_clips_scan  # Exercise the real scheduler with a synchronous worker.
    inline_worker(monkeypatch)
    now = [1000]
    monkeypatch.setattr(app.time, 'time', lambda: now[0])
    api._scan_clips = Mock()
    api._schedule_nas_backfill = Mock()
    api._clips_scan_busy = False
    api._clips_scanned_at = now[0]
    api._ensure_clips_scan()
    assert api._scan_clips.call_count == 1 and not api._clips_dirty
    now[0] += 299
    api._ensure_clips_scan()
    assert api._scan_clips.call_count == 1
    api._schedule_nas_backfill.assert_called_once_with(force=False)
    now[0] += 1
    api._ensure_clips_scan()
    assert api._scan_clips.call_count == 2
    api._clips_recording = True
    api._hero()
    api._ensure_clips_scan()
    assert api._scan_clips.call_count == 3
    api._host = SimpleNamespace(offload_status=Mock(side_effect=[{'pending': 2}, {'pending': 1}]))
    api._swr_get = lambda key, fn: fn()
    api._offload_status()
    assert not api._clips_dirty
    api._offload_status()
    api._ensure_clips_scan()
    assert api._scan_clips.call_count == 4
    api._ensure_clips_scan(force=True)
    api._scan_clips.assert_called_with(force=True)


if __name__ == "__main__":
    # run_tests.py runs each file as a script; without this it would define the
    # tests, run none of them and report a pass.
    sys.exit(pytest.main([__file__, "-q", "-p", "no:cacheprovider"]))
